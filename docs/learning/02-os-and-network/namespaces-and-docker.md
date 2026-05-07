# Linux namespaces, cgroups, OverlayFS — анатомия Docker

## Что мы изучаем и зачем

«Контейнер» — это не виртуализация. У контейнера нет своего ядра, нет своего гипервизора, нет своей таблицы прерываний. Это всего лишь **процесс** (или группа процессов), у которого ядро Linux обманывает зрение в нескольких ключевых местах: «эта PID-таблица — твоя личная», «эта сеть — твоя», «эта файловая система — твой root». Под этими тремя обманами лежит ровно **семь механизмов** ядра, которые мы и разберём.

Эта глава нужна, чтобы вы могли посмотреть на `shermos_bot_postgres_1` и сказать: «вот это — обычный postgres-процесс на нашем хосте, у него `task_struct`, `mm_struct`, открытые FD; просто его `nsproxy` указывает на отдельные namespace'ы, а его cgroup лимитирует RAM до 1 GB». Никакой магии. Только разборка контейнерной идиомы на её части.

## Определения

!!! note "Семь namespaces, два механизма ресурсов"
    **Namespace** — Linux-механизм изоляции одного из видов глобальных ресурсов. Семь видов: `pid`, `mnt`, `net`, `uts`, `ipc`, `user`, `cgroup`. Создаются `clone(2)` с флагом `CLONE_NEW*` или `unshare(2)`. Описаны в [man 7 namespaces](https://man7.org/linux/man-pages/man7/namespaces.7.html).
    
    **cgroup v2** — единая иерархия контроля ресурсов в `/sys/fs/cgroup/`. Каждой группе можно сказать: не больше X% CPU, не больше Y MB RAM, лимит I/O bandwidth. Управляется через файлы интерфейса (`memory.max`, `cpu.max`).
    
    **OverlayFS** — слоённая read-only/read-write файловая система. Основа Docker-образов. Реализована модулем [fs/overlayfs](https://github.com/torvalds/linux/tree/master/fs/overlayfs).
    
    **runc** — низкоуровневый OCI runtime, реализующий «открытие» намсспейсов и cgroups для контейнера. Файл [runc.go](https://github.com/opencontainers/runc).
    
    **containerd** — daemon-обёртка над runc, занимается образами, их распаковкой, lifecycle. Docker daemon → containerd → runc — три уровня абстракции, каждый со своей ролью.

## Часть А. Семь namespaces

Каждый процесс в Linux имеет ссылку на структуру [`struct nsproxy`](https://github.com/torvalds/linux/blob/master/include/linux/nsproxy.h):

```c
struct nsproxy {
    refcount_t count;
    struct uts_namespace *uts_ns;
    struct ipc_namespace *ipc_ns;
    struct mnt_namespace *mnt_ns;
    struct pid_namespace *pid_ns_for_children;
    struct net *net_ns;
    struct time_namespace *time_ns;
    struct time_namespace *time_ns_for_children;
    struct cgroup_namespace *cgroup_ns;
};
```

Когда процесс делает `clone(... CLONE_NEWPID ...)`, ядро создаёт новый `pid_namespace` и подменяет ссылку. Когда читаем `/proc/<pid>`, ядро отдаёт информацию через namespace этого процесса — поэтому `ps` внутри контейнера показывает «свой» PID 1.

### А.1. PID namespace

Без PID-namespace вы видите все процессы хоста. Внутри контейнера — только свои. PID 1 контейнера — это `task_struct`, у которой в её PID-namespace `pid=1`, но в host PID-namespace она же имеет, например, `pid=43217`.

Посмотрите своими глазами:

```bash
# на хосте: PID процесса postgres внутри контейнера
docker inspect -f '{{.State.Pid}}' shermos_bot_postgres_1
# например: 43217

# а внутри контейнера тот же процесс — PID 1
docker exec shermos_bot_postgres_1 ps -ef | head -3
# UID PID PPID ... CMD
# postgres 1 0 ... postgres
```

Это один и тот же `task_struct`. Просто `__task_pid_nr_ns(task, PIDTYPE_PID, ns)` ([include/linux/pid.h](https://github.com/torvalds/linux/blob/master/include/linux/pid.h)) возвращает разные значения для разных namespace'ов.

🔬 **Важный нюанс:** PID 1 контейнера обязан выполнять обязанности init: reap'ать зомби и обрабатывать `SIGCHLD`. Если ваш entrypoint — обычная программа, не умеющая reap'ать (например, `gunicorn`), вы получите медленное накопление зомби. Поэтому для своих образов часто используют `tini` как PID 1: он маленький, всё что делает — делегирует в дочерний и грамотно reap'ает.

### А.2. Network namespace

У каждого net-namespace — **своя** routing table, **своя** ARP-таблица, **свой** conntrack, **свои** интерфейсы. На хосте `ip addr` показывает `eth0`, `lo`, `docker0`. Внутри контейнера — только `lo` и `eth0` (на самом деле — конец veth-пары).

В ядре это [`struct net`](https://github.com/torvalds/linux/blob/master/include/net/net_namespace.h) — у каждого свой массив `inet_protos`, своя таблица hash для сокетов, свой netfilter state. Это объясняет, почему iptables-правила хоста **не действуют** внутри контейнера: они в другом `struct net`.

Подробно — в [Сеть Docker](../03-services/docker-network.md).

### А.3. Mount namespace

Каждый mnt-namespace имеет свою иерархию mountpoint'ов. Внутри контейнера `/proc/mounts` показывает только то, что смонтировано в его namespace, плюс что наследуется от родителя.

Контейнер делает [`pivot_root(2)`](https://man7.org/linux/man-pages/man2/pivot_root.2.html) — заменяет / на свой OverlayFS-merged dir, после чего хостовая иерархия для него **исчезает**.

🧪 Сделать руками:

```bash
sudo unshare --mount --pid --fork --user --map-root-user bash
# теперь вы в новых mnt+pid+user namespace
mount -t tmpfs none /tmp/x
ls /tmp/x   # видите свой tmpfs
# в другом терминале на хосте:
ls /tmp/x   # ваш tmpfs тут не виден
```

### А.4. UTS namespace

«UTS» от `uname` syscall. Изолирует hostname и domainname. Когда контейнер делает `hostname`, ядро лезет в его `uts_namespace`, не глобальный.

```bash
docker exec shermos_bot_postgres_1 hostname
# например, какой-то рандомный hex
```

### А.5. IPC namespace

Изолирует System V IPC (semaphores, message queues, shared memory) и POSIX message queues. У каждого ipc-namespace — свой набор `/proc/sysvipc/`. Это редко используется в современных контейнерах (System V IPC немодно), но изоляция есть.

### А.6. User namespace

Один из самых мощных и одновременно сложных. Внутри user-namespace процесс может быть `uid=0` (root), но снаружи он — обычный пользователь. Достигается через **uid mapping**: файл `/proc/<pid>/uid_map`:

```
0 1000 1
```

Означает «uid 0 внутри = uid 1000 снаружи, на 1 значение». То есть `root` контейнера = `ubuntu` хоста. Все capabilities, проверки доступа к файлам — относительно «снаружи».

Docker по умолчанию **НЕ использует** user-namespace (сложно настроить). Это означает: `root` внутри контейнера = реальный `root` на хосте, и `--privileged` контейнер может **сделать всё на хосте**. Поэтому разные mitigations (seccomp, capabilities drop, apparmor).

Чтобы включить — `dockerd --userns-remap=default`, тогда docker создаёт пользователя `dockremap` (uid обычно 100000+) и мапит контейнерных юзеров в него. Минусы — всё, что у нас в volume, должно быть chown'нуто на 100000+.

### А.7. Cgroup namespace

Самый молодой (Linux 4.6). Изолирует **видимость** cgroup-иерархии: внутри контейнера `/proc/self/cgroup` показывает «свою» относительную путь, не абсолютную хостовую. Чисто косметическое: ограничения работают и без него.

## Часть Б. cgroups v2

Cgroups (control groups) — механизм учёта и лимитирования ресурсов. С Ubuntu 22.04+ дефолт — **v2** (единая иерархия). У нас 24.04 — точно v2. Старая v1 (с отдельной иерархией на каждый controller) — deprecated.

### Б.1. Иерархия

Всё в `/sys/fs/cgroup/`. Каждая директория — это одна группа. Корень — root cgroup, всё ядро. Под ним:

```
/sys/fs/cgroup/
├── cgroup.procs            ← список PID в этой группе
├── cgroup.controllers      ← какие контроллеры доступны
├── cgroup.subtree_control  ← какие контроллеры включены для детей
├── cpu.max                 ← лимит CPU
├── memory.max              ← лимит RAM
├── memory.current          ← текущее потребление
├── system.slice/           ← группа для systemd-сервисов
│   ├── shermos-worker.service/
│   │   ├── cgroup.procs    ← все наши PID
│   │   ├── memory.max
│   │   ├── memory.current
│   │   └── ...
│   └── docker-<id>.scope/  ← группа для контейнера
└── user.slice/             ← интерактивные пользователи
```

### Б.2. Контроллеры

| Controller | Что лимитирует | Файлы интерфейса |
|------------|----------------|------------------|
| `cpu` | CPU bandwidth (quota/period) и weight | `cpu.max`, `cpu.weight` |
| `memory` | RAM + swap | `memory.max`, `memory.swap.max`, `memory.current` |
| `io` | block I/O | `io.max`, `io.weight` |
| `pids` | количество процессов | `pids.max` |

Файл `cpu.max` имеет формат `<quota> <period>`, в микросекундах. `200000 100000` означает «200% от одного CPU за период 100ms», т. е. 2 ядра.

`memory.max` — байты. `1073741824` = 1 GB. Превышение — кровавая смерть от [oom-killer](https://github.com/torvalds/linux/blob/master/mm/oom_kill.c).

### Б.3. Как ядро применяет лимит

Для CPU это [CFS bandwidth controller](https://github.com/torvalds/linux/blob/master/kernel/sched/fair.c) — каждые `period` µs ядро даёт группе `quota` µs процессорного времени; превышение — sleep до начала нового периода. Это объясняет, почему процессы в cgroup могут «спать», даже если CPU свободен.

Для memory — [memcg](https://github.com/torvalds/linux/blob/master/mm/memcontrol.c). При каждом allocation (`alloc_pages`) ядро инкрементит `memory.current` группы. При превышении `memory.max` — `try_charge_memcg` возвращает -ENOMEM и зовёт `mem_cgroup_oom`, который выбирает жертву и шлёт SIGKILL.

### Б.4. Где наши лимиты

```bash
# Контейнер postgres
cat /sys/fs/cgroup/system.slice/docker-*postgres*.scope/memory.max
cat /sys/fs/cgroup/system.slice/docker-*postgres*.scope/memory.current

# Сервис worker (если задан MemoryMax= в unit)
cat /sys/fs/cgroup/system.slice/shermos-worker.service/memory.max

# Топ потребителей
systemd-cgtop
```

## Часть В. OverlayFS

Каждый Docker-образ — это серия **слоёв** (layers), каждый — снимок изменений относительно нижнего. Контейнер видит их «склеенными» через OverlayFS.

### В.1. Структура

```
lowerdir = /var/lib/docker/overlay2/<id1>/diff:/var/lib/docker/overlay2/<id2>/diff:...
upperdir = /var/lib/docker/overlay2/<container>/diff
workdir  = /var/lib/docker/overlay2/<container>/work
merged   = /var/lib/docker/overlay2/<container>/merged
```

Mount: `mount -t overlay overlay -o lowerdir=...,upperdir=...,workdir=... merged`.

- **lowerdir** — read-only слои образа. Их может быть 1–125 штук, в порядке стека.
- **upperdir** — read-write слой контейнера. Все его изменения пишутся сюда.
- **workdir** — служебная директория для атомарных операций.
- **merged** — то, что видит контейнер как свой root.

### В.2. Что происходит при чтении

Запрос `read("/etc/postgresql.conf")`. Ядро ([fs/overlayfs/file.c](https://github.com/torvalds/linux/blob/master/fs/overlayfs/file.c)):

1. Смотрит upperdir — есть ли там этот файл? Если да — читает оттуда.
2. Иначе пробегает lowerdirs сверху вниз, находит первый с этим путём.
3. Если найден `whiteout` файл (special device) — значит, файл был удалён в upperdir.

### В.3. Что происходит при записи

Copy-on-write. Если мы пишем в файл, который сейчас в lowerdir:

1. Файл копируется в upperdir.
2. Запись идёт уже в upperdir-копию.

Это объясняет, почему запись в большой файл, лежащий в образе, тормозит на первой записи — нужно скопировать целиком.

### В.4. Удаление

Не настоящее. Создаётся специальный character device (`mknod`) с major=0, minor=0 в upperdir на месте удаляемого файла. Это **whiteout**, OverlayFS его интерпретирует как «файл скрыт».

### В.5. Производительность

Чтение из lowerdir — обычная скорость. Запись с CoW — одноразовый штраф на копирование. Поэтому postgres-data должна быть в **volume**, а не в writable layer контейнера: на каждой записи в файл будет CoW, что для БД смертельно.

## Часть Г. runc и OCI runtime spec

Когда `docker run` доходит до старта, под капотом происходит:

```
docker CLI → docker daemon → containerd → containerd-shim → runc
```

`runc` ([opencontainers/runc](https://github.com/opencontainers/runc)) принимает [OCI bundle](https://github.com/opencontainers/runtime-spec/blob/main/bundle.md) — директорию с `config.json` и `rootfs/`. В `config.json` описано всё, что нужно для запуска: список namespace'ов, cgroup-лимиты, каpабилитети, seccomp profile, маунты. runc:

1. Парсит `config.json`.
2. Делает `clone(2)` с нужными `CLONE_NEW*` флагами.
3. В дочернем — `setns`/`mount`/`mkdir`/`pivot_root`.
4. Применяет cgroup-лимиты (запись в `cgroup.subtree_control` и т. д.).
5. Применяет seccomp filter.
6. Сбрасывает capabilities, кроме разрешённых.
7. `execve(<entrypoint>)`.

После execve — это уже наш `postgres` процесс, со всем, что мы про него знаем (epoll, FD, sockets), просто запертый в namespace+cgroup.

`containerd-shim` — это маленький процесс, который остаётся живым «отцом» контейнера. Он делает `wait4()` на runc-child, держит stdout/stderr-pipe'ы, и когда контейнер завершается — рапортует containerd. Это позволяет рестартовать docker daemon без убиения контейнеров.

## Часть Д. Capabilities, seccomp, AppArmor

Даже если процесс — `uid=0` внутри контейнера, ядро дополнительно проверяет:

### Д.1. Capabilities

Список из 41 «способности» ([man 7 capabilities](https://man7.org/linux/man-pages/man7/capabilities.7.html)). Например:

- `CAP_NET_ADMIN` — конфигурировать сеть.
- `CAP_SYS_ADMIN` — почти всё (читать `/dev/mem`, мутировать namespace'ы…).
- `CAP_NET_BIND_SERVICE` — слушать на портах <1024.

Docker по умолчанию даёт ~14 capabilities из 41. Остальные **drop'нуты** в bitmask'е процесса, и любой `capable()` check ([include/linux/capability.h](https://github.com/torvalds/linux/blob/master/include/linux/capability.h)) в ядре их не пропустит.

`docker run --cap-add SYS_ADMIN` добавляет, `--cap-drop ALL` убирает все.

### Д.2. seccomp

[Secure computing mode](https://man7.org/linux/man-pages/man2/seccomp.2.html) — фильтр syscalls. Docker по умолчанию применяет `default.json` profile, блокирующий ~50 потенциально опасных syscalls (включая `kexec_load`, `mount`, `unshare`, `bpf`).

При вызове запрещённого syscall ядро возвращает `EPERM` (или убивает процесс — зависит от настройки фильтра).

Технически — это BPF-программа, прикреплённая через `prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, &fprog)`.

### Д.3. AppArmor / SELinux

Mandatory access control. На Ubuntu — AppArmor по умолчанию. Docker применяет profile `docker-default`, ограничивающий доступ к `/proc/sys/...`, `/sys/...`, `mount` и пр.

## Часть Е. Что мы видим в нашем проекте

Два контейнера — `shermos_bot_postgres_1` и `shermos_bot_redis_1`:

```bash
# Сравните namespaces процесса postgres внутри контейнера и любого процесса хоста
docker inspect -f '{{.State.Pid}}' shermos_bot_postgres_1
# скажем 43217
sudo ls -l /proc/43217/ns/
# увидите ссылки вида net:[4026531992]
sudo ls -l /proc/$$/ns/
# у вашего шелла — другие inode'ы для net, mnt, pid

# Cgroup лимит
cat /sys/fs/cgroup/system.slice/docker-*$(docker inspect -f '{{.Id}}' shermos_bot_postgres_1)*.scope/memory.max
# либо "max" (без лимита), либо число в байтах

# OverlayFS: где live-слой контейнера
docker inspect -f '{{.GraphDriver.Data.UpperDir}}' shermos_bot_postgres_1

# Открытые FD postgres'а — это всё ещё обычный процесс, ядро не скрывает FD
sudo ls -l /proc/43217/fd | head -10
```

Сами Python-сервисы (`shermos-api`, `shermos-worker`) **не в Docker**. У них свои systemd-cgroups в `/sys/fs/cgroup/system.slice/shermos-*.service/`. Их net-namespace — host. Это сделано осознанно: упрощает strace/py-spy/journalctl и убирает один слой NAT.

## Что попробовать

!!! example "Соберите контейнер руками"
    ```bash
    # 1. Скачать busybox rootfs
    mkdir -p /tmp/myrootfs && cd /tmp/myrootfs
    docker export $(docker create busybox) | tar x
    
    # 2. Запустить shell в новом mount+pid+net+uts namespace
    sudo unshare --mount --pid --uts --net --fork --pivot-root \
        /usr/sbin/chroot /tmp/myrootfs /bin/sh
    # Вы внутри. ps — только sh и unshare. ip a — пусто.
    
    # 3. На хосте создать veth-пару и закинуть один конец внутрь
    sudo ip link add veth-host type veth peer name veth-cont
    sudo ip link set veth-cont netns <PID-of-unshare>
    # ...настроить IP, проверить ping
    ```
    
    Это и есть в чистом виде то, что делает runc.

    ```bash
    # Все ваши namespace'ы прямо сейчас
    ls -l /proc/self/ns/
    
    # Iterate по namespaces всех процессов в системе
    sudo lsns
    
    # Видеть конкретные cgroup-лимиты
    systemd-cgls
    systemd-cgtop
    
    # Какой OverlayFS-mount соответствует postgres-контейнеру
    mount | grep $(docker inspect -f '{{.Id}}' shermos_bot_postgres_1 | head -c 12)
    ```

🧪 **Бонус — сделать «контейнер» из 30 строк bash:** см. блог [«rootless containers from scratch»](https://ericchiang.github.io/post/containers-from-scratch/) Eric Chiang. Полезное упражнение.

## Контрольные вопросы

1. Что такое PID 1 в контейнере, и как он связан с PID этого процесса на хосте? Может ли PID 1 контейнера получить SIGKILL от хост-shell'а?
2. Почему запись в большой файл из read-only слоя образа тормозит на первой записи, но не на второй?
3. Что произойдёт, если процесс в контейнере попытается сделать `mount(2)`?
4. Какие capabilities нужны, чтобы процесс мог сменить network configuration хоста? Какие из них docker даёт по умолчанию?
5. Если cgroup memory.max=1G и процесс просит 2G — он получит ENOMEM или будет убит OOM-killer'ом? От чего это зависит?

## Ссылки

- [man 7 namespaces](https://man7.org/linux/man-pages/man7/namespaces.7.html), [man 7 cgroups](https://man7.org/linux/man-pages/man7/cgroups.7.html), [man 7 capabilities](https://man7.org/linux/man-pages/man7/capabilities.7.html)
- [include/linux/nsproxy.h](https://github.com/torvalds/linux/blob/master/include/linux/nsproxy.h)
- [kernel/cgroup/cgroup.c](https://github.com/torvalds/linux/blob/master/kernel/cgroup/cgroup.c)
- [fs/overlayfs/](https://github.com/torvalds/linux/tree/master/fs/overlayfs) — OverlayFS-имплементация
- [opencontainers/runc](https://github.com/opencontainers/runc), [opencontainers/runtime-spec](https://github.com/opencontainers/runtime-spec)
- [containerd](https://github.com/containerd/containerd)
- Книга: «Linux Kernel Development», Robert Love — главы про процессы и namespace.

## Дальше

[systemd: 5 сервисов Shermos](../03-services/systemd.md).
