# Docker Compose: Postgres и Redis

## Что мы изучаем и зачем

`docker-compose.prod.yml` поднимает у нас два stateful-сервиса — Postgres и Redis. На вид это пара YAML-полей и одна команда `docker compose up -d`. Под капотом — слойный файловой системой, namespace'ы, NAT-правила, healthcheck-демон, named volumes и собственный DNS.

Эта глава — про то, что **именно** делает `docker compose up` шаг за шагом, какие YAML-поля важны, чем `image: postgres:16-alpine` отличается от `postgres:16`, и почему named volume переживёт `docker compose down`, но не `docker compose down -v`.

Глава длинная. Если торопитесь — читайте только Часть А (жизненный цикл) и «В нашем проекте».

## Определения

!!! note "Ключевые понятия"
    **Docker Compose** — инструмент для оркестрации нескольких контейнеров одной командой через YAML. С Compose v2 — это **plugin** к `docker` CLI (бинарь `/usr/libexec/docker/cli-plugins/docker-compose`), а не отдельная утилита. Старая v1 на Python (`docker-compose`) — deprecated.
    
    **Image** — read-only набор слоёв, из которого порождаются контейнеры. Хранится в `/var/lib/docker/overlay2/<sha>/`.
    
    **Layer** — иммутабельный rootfs-snapshot, результат одной директивы Dockerfile (`RUN`, `COPY`, …). Слои объединяются через overlay2-mount.
    
    **Volume** — независимый от контейнера persistent storage. Named volume хранится в `/var/lib/docker/volumes/<name>/_data`. Bind mount — это просто `mount --bind` хостовой директории.
    
    **Healthcheck** — команда, которую docker daemon периодически выполняет внутри контейнера; её exit code определяет состояние `healthy`/`unhealthy`.

## Часть А. Жизненный цикл `docker compose up -d`

Команда `docker compose -f docker-compose.prod.yml up -d` делает следующее, по шагам:

### А.1. Парсинг YAML и резолв переменных

Compose читает указанный файл, дополняет его `extends:` (у нас `docker-compose.yml` как базовый — см. конец главы), подставляет `${POSTGRES_PASSWORD}` из `.env`. Команда `docker compose config` показывает финальный YAML после всех подстановок — полезно, если запутались, что именно поднимется.

### А.2. Выбор имени проекта

Имя проекта по умолчанию — имя директории, в которой лежит compose-файл (`shermos_bot`). Все ресурсы тегаются им: контейнеры — `shermos_bot-postgres-1`, сеть — `shermos_bot_default`, volume — `shermos_bot_postgres_data`. Можно переопределить через `--project-name` или `COMPOSE_PROJECT_NAME=...`.

### А.3. Резолв и pull образов

Для каждого сервиса с `image: <ref>`:

1. Compose проверяет локальный кэш через `docker image inspect <ref>`.
2. Если нет — `docker pull <ref>`. Под капотом docker daemon запрашивает Docker Hub (или другой registry) через [Registry HTTP API V2](https://distribution.github.io/distribution/spec/api/), скачивает manifest (JSON со списком слоёв и их sha256), затем тянет каждый слой как `application/vnd.docker.image.rootfs.diff.tar.gzip`.
3. Слой кэшируется в `/var/lib/docker/overlay2/<sha>/`. Если такой sha уже есть от другого образа — повторно не качается. Это и есть дедупликация: `postgres:16-alpine` и `postgres:17-alpine` шарят все общие base-слои.

### А.4. Создание сети

Если в compose не указана `networks:` — Compose создаёт **user-defined bridge network** `<project>_default`. Это означает:

```bash
docker network create --driver bridge shermos_bot_default
```

Под капотом docker daemon через netlink ([RTM_NEWLINK](https://github.com/torvalds/linux/blob/master/net/core/rtnetlink.c)) создаёт bridge-интерфейс `br-<id>` и настраивает на нём IPAM-выданный диапазон (например, `172.18.0.0/16`). Подробно — в [следующей главе](docker-network.md).

Главное отличие user-defined bridge от дефолтного `docker0`: у user-defined есть встроенный DNS-сервер на `127.0.0.11`, который резолвит имя сервиса (`postgres`) в IP контейнера. Так наш bridge может ходить по имени `postgres:5432`, а не запоминать `172.18.0.2:5432`.

### А.5. Создание volumes

Для секции `volumes: postgres_data:` Compose делает:

```bash
docker volume create shermos_bot_postgres_data
```

Это создаёт директорию `/var/lib/docker/volumes/shermos_bot_postgres_data/_data` и записывает метаданные в `/var/lib/docker/volumes/shermos_bot_postgres_data/opts.json`. На уровне ФС — обычная директория с правами `root:root 0755`. Когда контейнер замонтирует её на `/var/lib/postgresql/data`, postgres-процесс внутри (под uid 999) запишет туда свои файлы.

### А.6. Создание контейнеров

Для каждого сервиса Compose делает `docker create`:

```bash
docker create \
  --name shermos_bot-postgres-1 \
  --network shermos_bot_default \
  --restart unless-stopped \
  -e POSTGRES_DB=shermos_bot -e POSTGRES_USER=shermos -e POSTGRES_PASSWORD=*** \
  -v shermos_bot_postgres_data:/var/lib/postgresql/data \
  -p 127.0.0.1:5432:5432 \
  --health-cmd 'pg_isready -U shermos -d shermos_bot' \
  --health-interval 10s --health-timeout 5s --health-retries 5 \
  postgres:16-alpine
```

`docker create` под капотом — это:

1. **Распаковка слоёв.** overlay2 строит rootfs из read-only-слоёв образа + read-write upper layer для контейнера.
2. **Создание namespace'ов.** `clone(2)` с флагами `CLONE_NEWPID`, `CLONE_NEWNET`, `CLONE_NEWNS`, `CLONE_NEWUTS`, `CLONE_NEWIPC` (и `CLONE_NEWUSER`, если включено userns-remap).
3. **Создание cgroup.** `/sys/fs/cgroup/docker/<container-id>/`.
4. **Запись config.json.** `/var/lib/docker/containers/<id>/config.v2.json` с полным состоянием контейнера.

После `create` контейнер существует, но `docker ps` его не показывает — он в состоянии `created`. Чтобы запустить:

### А.7. Старт

`docker start <id>` инициирует:

1. **Создание veth-пары.** Один конец — внутрь netns контейнера как `eth0`, другой — в bridge-сеть compose как `vethXXX`.
2. **Применение iptables-правил** в `nat` таблице для проброса портов (`-p 127.0.0.1:5432:5432`).
3. **Запуск init-процесса контейнера.** Это либо `tini` (если в образе настроен entrypoint), либо сразу `ENTRYPOINT` команда.
4. **Привязка stdout/stderr** к docker daemon через named pipes — это и есть то, что вы видите в `docker logs`.

Для `postgres:16-alpine` entrypoint — скрипт [docker-entrypoint.sh](https://github.com/docker-library/postgres/blob/master/16/alpine3.20/docker-entrypoint.sh). Он делает `initdb` (если `PGDATA` пустая), накатывает init-скрипты из `/docker-entrypoint-initdb.d/*.sql`, потом запускает `postgres` как PID 1 контейнера.

## Часть Б. Слои образа и кэширование

`postgres:16-alpine` — это `~80 MB` несжатого образа из примерно 6 слоёв:

1. base-слой Alpine (`alpine:3.20`) — `~7 MB`.
2. установка `tzdata`, `gosu`.
3. установка `postgresql16` через `apk add`.
4. создание пользователя `postgres` (uid 999).
5. установка entrypoint-скрипта.
6. `CMD ["postgres"]`.

Когда вы строите свой Dockerfile (у нас — `Dockerfile` для воркера), каждая директива — новый слой. Кэш работает так:

- Для `RUN apt-get install -y python3` Docker вычисляет хэш от инструкции + предыдущего слоя. Если хэш не изменился — берёт готовый слой из кэша.
- `COPY requirements.txt /app/` — хэш зависит от содержимого скопированных файлов. Если `requirements.txt` не менялся, слой переиспользуется. Поэтому правильно сначала `COPY requirements.txt`, потом `RUN pip install -r requirements.txt`, и только потом `COPY . /app/`.
- `RUN pip install ...` — кэш ломается, как только изменился предыдущий слой (т.е. `requirements.txt`).

Вся механика — [Dockerfile reference](https://docs.docker.com/engine/reference/builder/) и [BuildKit](https://github.com/moby/buildkit).

## Часть В. Volumes vs bind mounts vs tmpfs

Три способа дать контейнеру persistent storage:

### В.1. Named volume

```yaml
volumes:
  - postgres_data:/var/lib/postgresql/data
```

Хранится в `/var/lib/docker/volumes/<name>/_data`. Управляется docker-демоном. Плюсы:

- независим от пути на хосте — ничего не сломается, если кто-то перенесёт проект;
- работает на всех платформах (Linux, macOS, Windows) одинаково;
- docker может делать `docker volume cp`, `docker volume backup`.

Минус: труднее заглянуть глазами (нужно `sudo ls /var/lib/docker/volumes/...`).

### В.2. Bind mount

```yaml
volumes:
  - ./data:/app/data
```

Это `mount --bind` директории хоста в контейнер. Плюсы — сразу видно на хосте. Минусы:

- права (uid/gid) могут не совпадать. Postgres внутри — uid 999. Если хостовая `./data` принадлежит uid 1000, postgres получит permission denied.
- зависит от абсолютного пути на хосте.

У нас bind-mount используется только для read-only `credentials.json` и для медиа-директории.

### В.3. tmpfs

```yaml
tmpfs:
  - /tmp
```

Эфемерное хранилище в RAM. Не выживает рестарт контейнера. Используется для секретов и кэша.

## Часть Г. Networks: bridge с DNS

Compose v2 по умолчанию **создаёт user-defined bridge** для каждого проекта. Это важно: дефолтный `docker0` (без compose) **не имеет DNS** — там приходится использовать IP-адреса. У нас же из bridge-сети сервис `postgres` доступен по имени, потому что docker daemon поднимает встроенный DNS-сервер на `127.0.0.11:53` внутри netns каждого контейнера.

Внутри контейнера `/etc/resolv.conf`:

```
nameserver 127.0.0.11
options ndots:0
```

Когда наш Python (если бы крутился в контейнере) делает `getaddrinfo("postgres", ...)`, glibc через NSS обращается к `127.0.0.11`, и docker отвечает «172.18.0.2». Этот DNS работает только внутри сети — на хосте `getent hosts postgres` ничего не даст. На хосте же `127.0.0.1:5432` работает через port mapping.

Подробности про bridge, veth, NAT — в [главе Docker network](docker-network.md).

## Часть Д. Healthcheck

Из нашего `docker-compose.yml`:

```yaml
healthcheck:
  test: ["CMD-SHELL", "pg_isready -U $${POSTGRES_USER} -d $${POSTGRES_DB}"]
  interval: 10s
  timeout: 5s
  retries: 5
```

Что это значит:

- **`test`** — что выполнять. `CMD-SHELL` — через `sh -c`. Альтернатива `CMD` — `exec` напрямую. (Двойной `$$` — экранирование `$` в YAML+compose, чтобы получился одинарный `$` для shell.)
- **`interval`** — раз в сколько проверять.
- **`timeout`** — сколько ждать exit от healthcheck-команды.
- **`retries`** — сколько неудачных проверок подряд до переключения в `unhealthy`. По умолчанию контейнер `starting` первые `start_period` секунд (по умолчанию 0).

Docker daemon хранит результаты в `/var/lib/docker/containers/<id>/config.v2.json` под полем `State.Health`. Команда `docker inspect <id> -f '{{.State.Health.Status}}'` возвращает `starting` / `healthy` / `unhealthy`.

В нашем `docker-compose.prod.yml` зависимости `depends_on: postgres: condition: service_healthy` означают: «не стартуй worker-контейнер, пока postgres не получит status healthy». Compose опрашивает API daemon до тех пор, пока условие не выполнится. На хост-уровне (где у нас systemd-сервисы) это не работает — там мы вынуждены делать `ExecStartPre=/bin/sleep 2` или `Restart=on-failure`.

## Часть Е. Restart policy

```yaml
restart: unless-stopped
```

Варианты:

- **`no`** — никогда не перезапускать.
- **`on-failure[:max-retries]`** — перезапускать при exit code != 0.
- **`always`** — перезапускать всегда, включая после `docker stop`.
- **`unless-stopped`** — перезапускать всегда, **кроме** случая когда контейнер был остановлен явно через `docker stop`.

Кто это делает: docker daemon (`dockerd`). При его собственном рестарте (например, `systemctl restart docker`) контейнеры с `restart: always`/`unless-stopped` поднимаются автоматически. На уровне процесса нет «exec wrapper'а» — daemon просто помнит политику и держит цикл `wait → respawn`.

Для нашего случая `unless-stopped` важно: при `docker compose stop` — postgres остаётся выключенным до явного `start`. Без этого было бы нелепо: остановили на профилактику — а оно само поднялось.

## Часть Ж. Наш docker-compose.prod.yml построчно

Финальный файл (после `extends` и подстановок) для prod:

```yaml
services:
  postgres:
    image: postgres:16-alpine
    environment:
      POSTGRES_DB: shermos_bot
      POSTGRES_USER: shermos
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}
    ports:
      - "127.0.0.1:5432:5432"
    volumes:
      - postgres_data:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U $${POSTGRES_USER} -d $${POSTGRES_DB}"]
      interval: 10s
      timeout: 5s
      retries: 5
    restart: unless-stopped

  redis:
    image: redis:7-alpine
    ports:
      - "127.0.0.1:6379:6379"
    volumes:
      - redis_data:/data
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]
      interval: 10s
      timeout: 5s
      retries: 5
    restart: unless-stopped

volumes:
  postgres_data:
  redis_data:
```

Заметные детали:

- **`postgres:16-alpine`**. Alpine-варианты используют musl-libc вместо glibc. Меньше размер (~80 MB против ~140 MB), но иногда возникают сюрпризы с DNS-резолвером (musl старательнее уважает `/etc/resolv.conf` — некоторые библиотеки рассчитывали на glibc-поведение). Для PostgreSQL никаких проблем не наблюдается.
- **`postgres:16` без minor**. `16` — это «latest 16.x». Daemon автоматически подберёт `16.5`, `16.6`, ... при `docker pull`. Если хотите фиксации — `postgres:16.5-alpine`.
- **`127.0.0.1:5432:5432`** — port mapping **только на loopback** хоста. Это критично: внешний интерфейс (`ens5`) не получит правил DNAT. Любой пакет извне на 5432 хоста будет dropped (или принят сервисом, если бы он там был — но его нет).
- **`POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}`** — берётся из `.env`. Compose читает `.env` автоматически, если он лежит рядом с compose-файлом.

## Часть З. Что делает entrypoint postgres'а

При первом старте volume'а пустой. Что делает entrypoint-скрипт:

1. Видит, что `$PGDATA=/var/lib/postgresql/data` пустая.
2. Запускает `initdb` под uid 999 — создаёт системные каталоги, шаблонные базы.
3. Запускает временный postgres на unix-socket'е (без TCP).
4. Создаёт базу `$POSTGRES_DB`, роль `$POSTGRES_USER` с паролем `$POSTGRES_PASSWORD`.
5. Применяет файлы из `/docker-entrypoint-initdb.d/*.sql` и `*.sh` в алфавитном порядке (мы не используем).
6. Останавливает временный postgres.
7. Делает `exec postgres ...` — теперь PID 1 в контейнере это `postgres`.

При повторном старте (volume не пустой) шаги 2–6 пропускаются — сразу `exec postgres`. См. [docker-library/postgres/16/alpine](https://github.com/docker-library/postgres/tree/master/16/alpine3.20).

## В нашем проекте

| Что | Где | Деталь |
|-----|-----|--------|
| compose-файл prod | `docker-compose.prod.yml` (root) | extends `docker-compose.yml` |
| базовый compose | `docker-compose.yml` | postgres + redis |
| connection-строка | `[src/db/postgres.py](../../../src/db/postgres.py)` | `postgres://shermos:***@127.0.0.1:5432/shermos_bot` |
| Redis URL | `[src/db/redis_client.py](../../../src/db/redis_client.py)` | `redis://127.0.0.1:6379/0` |
| systemd-зависимость | unit-файл API/worker | `After=docker.service` |

Обратите внимание: воркер и API в текущей prod-схеме **запускаются systemd напрямую на хосте**, а не из compose. Они подключаются к Postgres через `127.0.0.1:5432` благодаря port mapping. В compose-файле есть `worker:` сервис, но он не используется в prod (для него нужно было бы перейти к Dockerfile-сборке Python-кода).

## Что попробовать

!!! example "Команды на проде"
    ```bash
    cd /home/ubuntu/shermos_bot
    
    # 1) Состояние стека
    docker compose -f docker-compose.prod.yml ps
    
    # 2) Финальный YAML после всех подстановок
    docker compose -f docker-compose.prod.yml config
    
    # 3) Логи postgres за последние 100 строк
    docker compose -f docker-compose.prod.yml logs --tail=100 postgres
    
    # 4) Метаданные тома
    docker volume inspect shermos_bot_postgres_data
    
    # 5) Сколько диска занято Docker'ом и где
    sudo du -sh /var/lib/docker/{overlay2,volumes,containers}
    
    # 6) Прямо в Postgres через docker exec
    docker exec -it shermos_bot-postgres-1 psql -U shermos -d shermos_bot \
      -c '\dt+'
    
    # 7) Healthcheck-история
    docker inspect shermos_bot-postgres-1 \
      --format '{{json .State.Health}}' | jq .
    
    # 8) Какая сеть подключена и какие IP
    docker network inspect shermos_bot_default
    
    # 9) Список слоёв образа postgres
    docker history postgres:16-alpine
    
    # 10) Pruning неиспользованного (осторожно!)
    docker system df
    docker image prune -f  # удалит dangling images
    ```

## Контрольные вопросы

1. Что произойдёт с `postgres_data`, если вы сделаете `docker compose down`? А если `docker compose down -v`?
2. Чем `image: postgres:16-alpine` отличается от `image: postgres:16` по диску, по runtime поведению?
3. Если в `docker-compose.prod.yml` поменять `image: postgres:16-alpine` на `postgres:17`, что будет при `docker compose up -d`?
4. Зачем `127.0.0.1:5432:5432`, а не просто `5432:5432`? Какие риски у второго варианта?
5. Healthcheck `interval=10s, retries=5` — через сколько секунд unhealthy-контейнер можно увидеть в `docker ps`?

## Дальше

[Сеть Docker: bridge, iptables, conntrack](docker-network.md) — как пакет идёт от worker'а до Postgres-контейнера.
