# systemd: 5 сервисов Shermos

## Что мы изучаем и зачем

systemd — это первое, что запускается на нашей EC2-машине после initramfs, и единственное, что держит наши пять Python/Node-сервисов живыми. Если вы хотите понять, почему `systemctl restart shermos-worker` срабатывает за 50 миллисекунд, как именно `journalctl -u shermos-api` находит нужные строки в бинарном журнале, и почему упавший воркер не превращается в zombie-процесс — читайте дальше.

Глава систематизирует знания о PID 1 как явлении операционной системы, разбирает анатомию unit-файла на конкретном `shermos-worker.service` и доходит до точки соприкосновения с ядром: cgroup v2, в которой systemd запирает каждый сервис.

## Определения

!!! note "Ключевые понятия"
    **PID 1** — первый user-space процесс, которого ядро Linux запускает после загрузки. Это родитель всех остальных. Если PID 1 умирает, ядро паникует (`Kernel panic - not syncing: Attempted to kill init!`). Его задача — поднять остальное user-space и собирать осиротевших детей.
    
    **systemd** — конкретная реализация PID 1, доминирующая в современных дистрибутивах. Заменила SysV init и Upstart. Управляется через `systemctl`/`journalctl`/`loginctl`/`networkctl`/`systemd-cgls`.
    
    **Unit** — единица конфигурации. Виды: `.service` (демон), `.timer` (cron-замена), `.socket` (socket activation), `.mount`, `.target` (группа целей), `.slice` (cgroup-узел), `.scope` (внешне созданный процесс).
    
    **Target** — группа units, описывающая «состояние» системы. `multi-user.target` — обычный многопользовательский режим без X.
    
    **journald** — компонент systemd, собирающий все stdout/stderr запущенных units и системные сообщения. Хранит структурированные записи в бинарном формате в `/var/log/journal/`.

## Часть А. PID 1 как явление

### А.1. Что обязан делать init

Когда ядро Linux заканчивает загрузку (после initramfs), оно делает `execve("/sbin/init", ...)` в качестве первого user-space процесса. На этот процесс сразу накладываются три неотменяемые обязанности, прописанные в самом ядре ([kernel/exit.c](https://github.com/torvalds/linux/blob/master/kernel/exit.c)):

1. **Reaper зомби.** Когда любой процесс в системе умирает, его родитель должен сделать `wait4(2)`, чтобы освободить запись в `task_struct`. Если родитель умер раньше — сирота переусыновляется к PID 1, и теперь PID 1 обязан её закрыть. Если PID 1 не делает `wait()`, в системе накапливаются zombie processes (`Z` в `ps`), и в конце концов кончится `pid_max`.

2. **Запуск user-space.** Подъём всех демонов, монтирование файловых систем (по `/etc/fstab` плюс `*.mount`-units), настройка сети, запуск `getty` на консолях.

3. **Обработка сигналов от ядра.** Например, при нажатии Ctrl+Alt+Del ядро шлёт PID 1 сигнал `SIGINT` (на самом деле в ядре это управляется через keyboard handler в `drivers/tty/vt/keyboard.c`). PID 1 решает, что с этим делать — у systemd по умолчанию это срабатывает как `systemctl reboot`.

### А.2. От SysV к systemd

Долгое время роль PID 1 исполнял **SysV init**: он читал `/etc/inittab`, по очереди запускал shell-скрипты из `/etc/rc.d/rcN.d/`, и на этом его осознанная работа заканчивалась. Слабые места:

- последовательный запуск, нет параллелизма — загрузка многосекундная;
- нет понятия зависимостей (только runlevel'ы 0–6, очень грубо);
- нет автоматического перезапуска упавшего демона;
- логирование на совести каждого скрипта (обычно `/var/log/<service>.log` без ротации).

**Upstart** (Ubuntu 9.10–14.04) ввёл event-driven модель, но не решил всех проблем. Победил **systemd** — он принёс параллельный запуск с графом зависимостей, автоматический рестарт, единый журнал, cgroup-учёт ресурсов и socket activation. С Ubuntu 16.04 он стандарт, у нас на 24.04 — `systemd 255`.

### А.3. Что значит «service is up» с точки зрения systemd

Каждый unit имеет состояние: `inactive` → `activating` → `active (running)` или `active (exited)` → `deactivating` → `inactive` или `failed`. Переход «активирован» определяется по полю `Type=`:

- `Type=simple` — считается активным, как только `fork+exec` ExecStart вернулся.
- `Type=forking` — считается активным после того, как родительский процесс умер, оставив дочерний (классический Unix-демон).
- `Type=oneshot` — выполнение разово, активным считается во время работы, переходит в `inactive` после exit 0.
- `Type=notify` — активным становится после того, как процесс послал `READY=1` через `sd_notify(3)`.
- `Type=dbus` — активным становится после регистрации указанного D-Bus имени.

Все наши сервисы — `Type=simple`, потому что Python-uvicorn и Node.js не делают «правильный» Unix-double-fork и не выпускают signal-via-D-Bus.

## Часть Б. Анатомия unit-файла

### Б.1. Полный пример

Ниже — `shermos-worker.service` с пояснениями. Реально файл живёт в `/etc/systemd/system/shermos-worker.service` на проде:

```ini
[Unit]
Description=Shermos worker (queue + outbox)
After=network-online.target docker.service
Wants=network-online.target
Requires=docker.service

[Service]
Type=simple
User=ubuntu
Group=ubuntu
WorkingDirectory=/home/ubuntu/shermos_bot
EnvironmentFile=/home/ubuntu/shermos_bot/.env
ExecStartPre=/bin/sleep 2
ExecStart=/home/ubuntu/shermos_bot/.venv/bin/python /home/ubuntu/shermos_bot/run_worker.py
Restart=on-failure
RestartSec=5s
StartLimitIntervalSec=300
StartLimitBurst=10
KillSignal=SIGTERM
KillMode=mixed
TimeoutStopSec=30s
StandardOutput=journal
StandardError=journal
SyslogIdentifier=shermos-worker
MemoryMax=1G
CPUQuota=150%

[Install]
WantedBy=multi-user.target
```

Каждое поле — отдельная история.

### Б.2. Зависимости: After, Wants, Requires, BindsTo, PartOf

Это самый запутанный раздел. Различия:

- **`After=X`** — упорядочивание. Если оба unit'а активируются в одном transaction'е, мы стартуем после X. Без него systemd запускает их параллельно.
- **`Wants=X`** — слабая зависимость. При активации нашего unit'а X тоже будет затянут. Если X не запустится — мы запустимся всё равно.
- **`Requires=X`** — жёсткая зависимость. Если X не запустится или упадёт — мы тоже не запустимся / погасимся.
- **`BindsTo=X`** — ещё жёстче, чем `Requires`. Не только на старте, но и runtime: если X упал — мы автоматически останавливаемся.
- **`PartOf=X`** — обратная сторона: если X останавливается или перезапускается — мы тоже.

В нашем `[Unit]` стоит `After=network-online.target docker.service` — это значит «не стартуй, пока сеть и docker не подняты». А `Requires=docker.service` означает «если docker не запустился — нам тоже стартовать смысла нет, выйди в failed». Это правильно: воркер без Postgres/Redis-контейнеров бесполезен. Ссылка на спецификацию: [man 5 systemd.unit](https://man7.org/linux/man-pages/man5/systemd.unit.5.html), [man 5 systemd.service](https://man7.org/linux/man-pages/man5/systemd.service.5.html).

### Б.3. Restart=on-failure и защита от crash loop

`Restart=on-failure` означает: «если процесс вышел с ненулевым exit code или с сигналом (кроме чистого SIGTERM от systemctl stop) — перезапусти». Альтернативы: `no`, `always`, `on-success`, `on-abnormal`, `on-watchdog`, `on-abort`.

`RestartSec=5s` — пауза между падением и перезапуском. Без неё systemd шарашил бы fork+exec в цикле, съедая CPU.

Самое важное — защита от бесконечного crash loop:

- `StartLimitIntervalSec=300` — окно в 300 секунд;
- `StartLimitBurst=10` — максимум 10 стартов в окне.

Если процесс падает быстрее, чем 10 раз за 5 минут, systemd переводит unit в `failed` и больше не пытается его поднять. В журнале появится `Start request repeated too quickly`. Это спасает машину: представьте, что Python кидает `SyntaxError` при импорте — без этого предохранителя 5400 запусков в час, 30% CPU отъедено впустую.

### Б.4. KillSignal, KillMode, TimeoutStopSec

При `systemctl stop shermos-worker` systemd шлёт процессу сигнал. Что именно:

- **`KillSignal=SIGTERM`** — это сигнал, которым systemd начинает останавливать. Стандарт. Python-приложение должно поставить `signal.signal(SIGTERM, handler)` и аккуратно закрыть пулы asyncpg/aiohttp.
- **`KillMode=mixed`** — посылаем SIGTERM главному процессу, а если время `TimeoutStopSec` истечёт — `SIGKILL` всем процессам в cgroup. Альтернативы: `control-group` (SIGTERM сразу всему cgroup), `process` (только главному), `none`.
- **`TimeoutStopSec=30s`** — сколько ждать «вежливого» завершения после SIGTERM. Если за 30 секунд не вышел — `SIGKILL`.

Для нашего воркера 30 секунд — это компромисс. LLM-вызов может идти 60+ секунд, и при рестарте мы хотим дать текущему запросу шанс закончиться. Но не вечно — иначе deploy будет вешаться.

### Б.5. EnvironmentFile

`EnvironmentFile=/home/ubuntu/shermos_bot/.env` — systemd прочтёт этот файл при старте и подставит переменные в окружение процесса. Формат — `KEY=value` без `export`. Если файл нет, по умолчанию это ошибка; через `EnvironmentFile=-/path` (с минусом) — игнорировать отсутствие.

Это критично для нас: `OPENAI_API_KEY`, `BRIDGE_SHARED_SECRET`, `POSTGRES_PASSWORD` лежат в `.env` с правами `0600 ubuntu:ubuntu`. systemd читает их от своего имени (root), но потом выполняет ExecStart от `User=ubuntu`, передавая переменные через `execve`'s `envp[]`.

## Часть В. Targets и порядок старта

`multi-user.target` — это то, во что мы хотим прийти. Это unit-«заглушка», который не запускает ничего сам, но `WantedBy=multi-user.target` в нашем `[Install]` означает: «когда система переходит в multi-user.target, добавь меня в transaction».

Когда вы делаете `systemctl enable shermos-worker.service`, systemd создаёт симлинк `/etc/systemd/system/multi-user.target.wants/shermos-worker.service → /etc/systemd/system/shermos-worker.service`. Именно по этому симлинку при следующей загрузке наш unit будет затянут.

Граф зависимостей можно посмотреть командой `systemctl list-dependencies multi-user.target`. Чтобы увидеть, что было до нас по времени и сколько мы стартовали, есть `systemd-analyze blame` и `systemd-analyze critical-chain`.

## Часть Г. journald

### Г.1. Бинарный формат

`journald` пишет логи в `/var/log/journal/<machine-id>/system.journal` (и ротирует на `system@*.journal`). Это **не текстовый файл**, а индексированный бинарный формат с дедупликацией строк, описанный в [Journal Export Format](https://systemd.io/JOURNAL_EXPORT_FORMATS/). У каждой записи — десятки структурированных полей:

- `__CURSOR` — уникальная позиция в журнале;
- `__REALTIME_TIMESTAMP` — UTC в микросекундах;
- `_PID`, `_UID`, `_GID`, `_COMM` — атрибуты процесса;
- `_SYSTEMD_UNIT` — какой unit это сгенерировал;
- `_SYSTEMD_CGROUP` — путь cgroup;
- `MESSAGE` — собственно текст;
- произвольные `KEY=value` от приложения.

### Г.2. Как туда попадают наши Python-логи

В unit-файле стоит `StandardOutput=journal`. Это значит, что systemd, перед запуском процесса, открывает unix-domain socket к journald и подменяет дескрипторы 1 и 2 на этот socket. Когда Python пишет в stdout/stderr, байты улетают в journald.

Если нужны структурированные поля (не просто `MESSAGE`, а `chat_id=12345`), есть пакет `systemd-python` с `journal.send()`, который шлёт в journald через native protocol. У нас этого нет — мы пишем JSON-строки, и `journalctl` показывает их как `MESSAGE`. Минус: нельзя сделать `journalctl _CHAT_ID=12345`. Плюс: проще.

### Г.3. Ротация

Конфиг — `/etc/systemd/journald.conf`. Главные ключи:

- `SystemMaxUse=` — максимум диска под persistent журнал. По умолчанию — 10% от ФС.
- `SystemKeepFree=` — оставлять минимум столько-то свободно.
- `SystemMaxFileSize=` — максимум на один `*.journal`-файл.
- `RuntimeMaxUse=` — то же, но для `/run/log/journal/` (в памяти, до загрузки `/var`).

Принудительная ротация: `journalctl --rotate`. Очистка старого: `journalctl --vacuum-size=500M`, `journalctl --vacuum-time=2weeks`. См. [man 5 journald.conf](https://man7.org/linux/man-pages/man5/journald.conf.5.html).

## Часть Д. systemd ↔ cgroup v2

### Д.1. Почему это интересно

Каждый запущенный сервис помещается в свой cgroup в иерархии cgroup v2:

```
/sys/fs/cgroup/system.slice/shermos-worker.service/
├── cgroup.procs           # PID'ы процессов в этой cgroup
├── cgroup.controllers     # активные контроллеры (memory, cpu, io, …)
├── memory.max             # лимит памяти
├── memory.current         # текущая память
├── cpu.max                # лимит CPU (quota period)
├── pids.current           # количество PID'ов
└── …
```

Это **не виртуализация**, а механизм учёта и ограничения ресурсов на уровне ядра. Когда мы пишем `MemoryMax=1G` в unit-файле, systemd:

1. Создаёт cgroup `/sys/fs/cgroup/system.slice/shermos-worker.service/`.
2. Записывает `1073741824` в `memory.max`.
3. Делает `fork()` + перед `exec()` записывает свой PID в `cgroup.procs` нового cgroup.
4. После этого `exec()` — и теперь все потомки тоже в этом cgroup.

Когда сумма RSS всех процессов в этом cgroup превысит лимит, ядро вызовет OOM killer **только внутри этого cgroup**, а не во всей системе. См. [Documentation/admin-guide/cgroup-v2.rst](https://github.com/torvalds/linux/blob/master/Documentation/admin-guide/cgroup-v2.rst).

### Д.2. CPUQuota=150%

`CPUQuota=150%` означает «полтора ядра в среднем». Реализуется через `cpu.max` cgroup-контроллера: `<quota> <period>`. Например, `150000 100000` — 150 ms работы каждые 100 ms wall-clock. Если процесс попытается съесть больше, ядро в `__schedule()` ([kernel/sched/core.c](https://github.com/torvalds/linux/blob/master/kernel/sched/core.c)) приостановит его до начала следующего period. Это hard-throttling — не «приоритет», а потолок.

### Д.3. Slices

`system.slice` — это сама `.slice`-unit, представляющая cgroup-узел. Иерархия: `-.slice` → `system.slice` → `shermos-worker.service`. Можно создать собственный slice (например, `shermos.slice`) и распределять между ним и его дочерними shared CPU-веса. Мы пока не делаем — сложности не оправдывают.

## В нашем проекте

Пять units на проде:

| Unit | ExecStart | Особенности |
|------|-----------|-------------|
| `shermos-api.service` | `python run_api.py` | `After=docker.service`, слушает 9443 |
| `shermos-worker.service` | `python run_worker.py` | `Requires=docker.service`, `MemoryMax=1G` |
| `shermos-wa-client.service` | `node /opt/whatsapp-bridge/dist/index.js` | `BRIDGE_ROLE=client`, порт 3001 |
| `shermos-wa-manager.service` | `node /opt/whatsapp-bridge/dist/index.js` | `BRIDGE_ROLE=manager`, порт 3002 |
| `shermos-webhook.service` | (decommissioned) | оставлен как `disabled` |

Все они зависят от `docker.service`, потому что Postgres и Redis крутятся в контейнерах и должны быть живы первыми. Bridge-сервисы дополнительно зависят от `network-online.target` (нужен внешний доступ к серверам Meta).

В коде воркера мы реагируем на SIGTERM через стандартные обработчики: см. [src/queue/worker.py:1039](../../../src/queue/worker.py) — там создаются background-таски `recover_stuck_jobs_periodic_loop` и сам loop. На остановку asyncio пробрасывает `CancelledError` в каждую корутину, и пулы (asyncpg, aiohttp) закрываются в `finally`-блоках.

## Что попробовать

!!! example "Команды на проде"
    ```bash
    # 1) Все наши сервисы разом — статус и сколько памяти
    systemctl status 'shermos-*'
    
    # 2) Точное содержимое unit-файла, как видит его systemd
    systemctl cat shermos-worker.service
    
    # 3) Live-логи воркера с ISO-таймстампами
    journalctl -u shermos-worker -f -o short-iso
    
    # 4) Только ERROR за последний час
    journalctl -u shermos-api --since "1 hour ago" -p err
    
    # 5) Структурированные поля одной записи
    journalctl -u shermos-worker -n 1 -o verbose
    
    # 6) В каком cgroup живёт сервис
    systemctl show shermos-worker -p ControlGroup
    cat /sys/fs/cgroup$(systemctl show shermos-worker -p ControlGroup --value)/memory.current
    
    # 7) Кто сейчас сколько ест
    systemd-cgtop
    
    # 8) Что задержало последнюю загрузку
    systemd-analyze blame | head -20
    systemd-analyze critical-chain shermos-worker.service
    
    # 9) Граф зависимостей сервиса
    systemctl list-dependencies shermos-worker.service
    
    # 10) Ротировать журнал прямо сейчас
    sudo journalctl --rotate && sudo journalctl --vacuum-size=500M
    ```

## Контрольные вопросы

1. Что произойдёт с дочерними процессами `shermos-worker`, если он упадёт SEGV? Кто их закроет?
2. Чем `Type=simple` отличается от `Type=notify`? Когда `notify` важен?
3. Если `Restart=on-failure`, а сервис вылетает за 1 секунду 100 раз подряд — что будет через минуту?
4. Как заставить systemd ограничить процесс 500 MB RAM, и что произойдёт при превышении?
5. Почему в `[Unit]` бывает `After=docker.service` без `Requires=docker.service` — какой это сценарий?

## Дальше

[Docker Compose: Postgres и Redis](docker-compose.md).
