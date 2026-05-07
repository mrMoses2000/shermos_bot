# Мониторинг и логи

## Что мы изучаем

Когда пользователь говорит «бот не отвечает», у нас 30 секунд на ответ «вот в чём дело». В этой главе мы строим **дерево диагностики**: какие слои системы есть, какие команды показывают состояние каждого, и в какой последовательности их обходить, чтобы за минуту локализовать проблему. Без этого «ничего не работает» превращается в бесконечное `tail -f` всего подряд.

Аудитория всё та же — системный программист на Linux. Поэтому здесь мы упираемся в `journalctl`, `systemd-cgtop`, `pg_stat_activity`, `redis-cli` и `py-spy`, а не в SaaS-дашборды.

!!! note "Определения"
    **journald** — компонент systemd, который агрегирует stdout/stderr всех юнитов плюс сообщения от ядра в **бинарный** журнал. Доступ — через `journalctl`. Альтернатива классическому `/var/log/syslog`, но с индексацией по unit, priority, time.

    **Runbook** — документированная последовательность команд, которые надо выполнить при конкретном симптоме. Цель — не думать в стрессе, а пройти по списку.

    **Метрика** — числовое значение, обновляемое во времени. Counter (только растёт), gauge (туда-сюда), histogram (распределение). Собираются Prometheus'ом по pull-модели через HTTP-эндпоинт.

    **SLO** (Service Level Objective) — целевой уровень качества: «95% сообщений обрабатываются за <30 секунд». Для определения «всё хорошо» / «есть проблема».

## Часть А. Слои мониторинга

```mermaid
flowchart TB
    HOST[Хост<br/>top, free, df, iostat] --> SD[systemd<br/>systemctl, systemd-cgtop]
    SD --> JRN[journald<br/>journalctl]
    JRN --> APP[Приложения<br/>structured logs + metrics]

    HOST -.-> NET[Сеть<br/>ss, tcpdump, iftop]
    HOST -.-> DOCKER[Docker<br/>docker stats]

    APP --> PG[Postgres<br/>pg_stat_activity]
    APP --> RD[Redis<br/>INFO, SLOWLOG]
    APP --> EXT[Внешние<br/>WhatsApp bridge, Gemini]
```

Слои сверху вниз:

| Слой | Что показывает | Команды |
|------|---------------|---------|
| Хост | CPU, RAM, swap, диск, IO | `top`, `htop`, `btop`, `free -h`, `df -h`, `iostat -x 2`, `vmstat 1` |
| systemd | Какие юниты живые, сколько ресурсов | `systemctl status 'shermos-*'`, `systemd-cgtop`, `systemctl is-active <u>` |
| journald | Что юниты пишут в stdout/stderr | `journalctl -u <u> -f`, `-p err`, `--since`, `-o json` |
| Сеть | Сокеты, трафик, пакеты | `ss -tnp`, `iftop`, `tcpdump -i any port 9443` |
| Docker | Контейнеры PG/Redis | `docker ps`, `docker stats`, `docker compose -f docker-compose.prod.yml logs` |
| Postgres | Активные запросы, размер БД | `psql ... -c 'SELECT ... FROM pg_stat_activity'`, slow log |
| Redis | Длины очередей, slow log | `redis-cli LLEN ...`, `INFO`, `SLOWLOG GET 10`, `MONITOR` |
| App | Outbox, jobs in flight, locks | SQL по `outbound_events`, `prometheus_client` метрики |
| WhatsApp bridge | Статус сессии Baileys | `journalctl -u shermos-wa-client -f`, `curl http://127.0.0.1:3001/health` |
| LLM | Внешний Gemini | `ps -ef \| grep gemini`, латентности в логах worker |

### top vs htop vs btop

Все три показывают «процессы и ресурсы», но:

- `top` — почти всегда установлен, минимальный, обновляется раз в секунду. Подходит для скриптов и для systemd-консоли без графики.
- `htop` — цветной, можно сортировать колонки клавишами, показывает дерево процессов (`F5`). Стандартный выбор для интерактива.
- `btop` — графики CPU/RAM/disk во времени, мышиный интерфейс. Тяжелее по CPU самого `btop`, поэтому на t3.medium при загрузке использовать осторожно.

### systemd-cgtop

`systemd-cgtop` — `top` для cgroups. Показывает CPU/RAM по юнитам, не по PID. Незаменим, когда надо понять «у меня worker ест 80% CPU или это api?»:

```
Control Group                       Tasks   %CPU   Memory
shermos-worker.service                  3   78.2   612.0M
shermos-api.service                     5    9.1   234.0M
docker-shermos_bot_postgres_1.scope     8    6.0   180.0M
shermos-wa-client.service               2    3.4    98.0M
```

## Часть Б. journald cookbook

Поскольку все наши юниты пишут в stdout, и systemd собирает это в journald, базовая команда диагностики — `journalctl`. Опции, которые надо знать наизусть:

| Опция | Что делает |
|-------|------------|
| `-u <unit>` | только этот юнит |
| `-f` | follow (как `tail -f`) |
| `-p err` | приоритет ≥ ERR (фильтр по syslog priority); `-p warning` ≥ WARN |
| `--since "10 minutes ago"`, `--until "now"` | временной диапазон (любой текстовый вариант, который parsуется systemd) |
| `-n 200` | последние 200 строк |
| `-o json` / `-o short-iso` / `-o cat` | формат вывода |
| `--no-pager` | без `less`, для скриптов |
| `--vacuum-size=500M` | удалить старые записи, оставив суммарно ≤ 500 MB |
| `--vacuum-time=2weeks` | удалить старше 2 недель |

Конфигурация ротации — `/etc/systemd/journald.conf`: `SystemMaxUse=`, `SystemMaxFileSize=`, `MaxRetentionSec=`. После правки — `sudo systemctl restart systemd-journald`.

Структурированные логи. Наш `setup_logger` ([src/utils/logger.py:43](../../../src/utils/logger.py)) включает `JsonFormatter` по умолчанию (LOG_FORMAT=json). Каждая строка — JSON-объект:

```json
{"ts":"2026-05-05T10:21:30+0000","level":"INFO","logger":"src.queue.worker","message":"job_picked_up","chat_id":996555123456,"queue":"queue:incoming"}
```

Это удобно для grep по полям через `jq`:

```bash
journalctl -u shermos-worker -o cat --since "10 min ago" \
  | jq 'select(.chat_id == 996555123456)'
```

Дополнительно — формат включает SystemdPriorityFormatter, который ставит `<3>`, `<4>`, `<6>` префиксы. Это нужно чтобы `journalctl -p err` работал по уровню Python-логгера, а не только по уровню systemd.

## Часть В. Runbooks

### Runbook 1 — «клиент жалуется, что бот не отвечает»

```bash
# 1. Найти chat_id по телефону
docker exec -i shermos_bot_postgres_1 \
  psql -U shermos -d shermos_bot -tAc \
  "SELECT chat_id FROM clients WHERE phone_e164 LIKE '%996555%';"
# допустим, chat_id = 996555123456

# 2. Последние входящие события
docker exec -i shermos_bot_postgres_1 \
  psql -U shermos -d shermos_bot -c \
  "SELECT id, created_at, status, length(payload::text) FROM inbound_events
   WHERE chat_id=996555123456 ORDER BY id DESC LIMIT 5;"
# если status='new' дольше 1 минуты — worker не обрабатывает

# 3. Состояние очередей
redis-cli -n 0 LLEN queue:incoming
redis-cli -n 0 LLEN queue:processing:client
redis-cli -n 0 LRANGE queue:processing:client 0 -1

# 4. Лок на этого пользователя?
redis-cli -n 0 TTL user:996555123456
# если -2 — лок не висит, не процессится
# если число — какой-то поток сейчас обрабатывает; не должно быть > 60 сек

# 5. Логи воркера за последние 10 минут
journalctl -u shermos-worker --since "10 minutes ago" -o cat \
  | grep 996555123456

# 6. Outbox: ответы готовятся к отправке?
docker exec -i shermos_bot_postgres_1 \
  psql -U shermos -d shermos_bot -c \
  "SELECT id, created_at, status, error FROM outbound_events
   WHERE chat_id=996555123456 ORDER BY id DESC LIMIT 5;"

# 7. Bridge живой?
journalctl -u shermos-wa-client --since "10 minutes ago" \
  | grep -E 'connected|logged_out|error' | tail -20
curl -s http://127.0.0.1:3001/health
```

Логика обхода: входящее → очередь → лок → лог обработки → исходящее → bridge. Где обрывается цепочка, там и проблема.

### Runbook 2 — «воркер ест 100% CPU»

```bash
# 1. Текущий стек — что прямо сейчас исполняется
sudo /home/ubuntu/.local/bin/py-spy dump \
  --pid $(pgrep -f run_worker.py | head -1)
# покажет фрейм за фреймом, видно ли застревание в одной функции

# 2. Профайл за 30 секунд (flame chart)
sudo py-spy record -d 30 -o /tmp/worker.svg \
  --pid $(pgrep -f run_worker.py | head -1)
scp aws-shermos1-frankfurt:/tmp/worker.svg ~/Downloads/
# открыть в браузере, найти, в каких функциях суммарно проведено больше всего времени

# 3. LLM: не зависает ли?
journalctl -u shermos-worker --since "5 min ago" -o cat \
  | jq 'select(.message | test("llm")) | {ts, message, duration_ms}'

# 4. Postgres: нет ли застрявших запросов
docker exec -i shermos_bot_postgres_1 \
  psql -U shermos -d shermos_bot -c \
  "SELECT pid, state, age(now(), query_start) AS age, query
   FROM pg_stat_activity WHERE state != 'idle' ORDER BY age DESC;"
```

[py-spy](https://github.com/benfred/py-spy) — sampling-профайлер для Python, читает через `process_vm_readv` из другого процесса, не требует инструментации, работает поверх живого продакшена. `dump` — снимок прямо сейчас, `record` — собирает samples несколько секунд и выдаёт svg-flamechart.

### Runbook 3 — «bridge отвалился»

```bash
# 1. Что говорит юнит
systemctl status shermos-wa-client
journalctl -u shermos-wa-client -n 200 --no-pager

# 2. Если "Connection closed" / "logged out" — нужен re-pair
#    (auth-state в Redis потерял валидность; нужен новый QR)
#    см. WHATSAPP_DUAL_BOT.md, раздел про /pair endpoint

# 3. Если "ECONNREFUSED" к 127.0.0.1:9443 — это API не слушает
systemctl status shermos-api
journalctl -u shermos-api -n 100

# 4. Если "ECONNREFUSED" к Postgres/Redis
docker ps | grep -E 'shermos.*(postgres|redis)'
docker logs shermos_bot_postgres_1 --tail 50
docker logs shermos_bot_redis_1 --tail 50
```

### Runbook 4 — «очередь растёт»

```bash
# Тренд длины очереди за последние минуты
for i in 1 2 3 4 5; do
  echo "$(date +%H:%M:%S) $(redis-cli LLEN queue:incoming)"
  sleep 5
done
# если число растёт — производство быстрее потребления

# Активные user-locks: чем больше, тем больше параллелизма
redis-cli --scan --pattern 'user:*' | wc -l
# нормально: ≤ max_llm_concurrency=2 (см. src/config.py)

# Recover stuck jobs — кто-то крашится мид-обработка?
journalctl -u shermos-worker --since "30 min ago" -o cat \
  | jq 'select(.message | test("recover_stuck"))'

# LLM-таймауты — основной кандидат на «медленно»
journalctl -u shermos-worker --since "30 min ago" -o cat \
  | jq 'select(.level == "ERROR" and (.message | test("llm")))'
```

Если очередь растёт, а LLM-вызовы по 30+ секунд — увеличить `max_llm_concurrency` (рискованно: упрётся в rate limits Gemini) или ускорить LLM (например, более лёгкая модель).

### Runbook 5 — «Postgres медленный»

```bash
# 1. Активные long-running запросы
docker exec -i shermos_bot_postgres_1 \
  psql -U shermos -d shermos_bot -c \
  "SELECT pid, age(now(), query_start) AS age, state, query
   FROM pg_stat_activity
   WHERE state != 'idle' AND age(now(), query_start) > interval '5 seconds'
   ORDER BY age DESC;"

# 2. IO на диске
iostat -x 2 5
# смотреть %util и await — если >80% util постоянно, упирается в диск

# 3. Bloat и vacuum
docker exec -i shermos_bot_postgres_1 \
  psql -U shermos -d shermos_bot -c \
  "SELECT relname, n_dead_tup, n_live_tup,
          round(100.0*n_dead_tup/NULLIF(n_live_tup,0),1) AS dead_pct
   FROM pg_stat_user_tables
   WHERE n_dead_tup > 1000 ORDER BY dead_pct DESC NULLS LAST;"
# если dead_pct > 30% на больших таблицах — VACUUM ANALYZE
```

### Runbook 6 — «disk full»

```bash
df -h /

# Кто съел?
sudo du -shx /var/lib/docker/{overlay2,volumes} \
              /var/log /home/ubuntu/shermos_bot/data \
              /home/ubuntu/.shermos-bridge-data 2>/dev/null

# journald
journalctl --disk-usage
sudo journalctl --vacuum-size=200M

# Кеш рендеров: `data/renders/`
du -sh /home/ubuntu/shermos_bot/data/renders
# если разросся — ручная чистка устаревших файлов

# Docker volumes
docker system df
docker system prune --volumes  # ОСТОРОЖНО: удалит неиспользуемые volumes
```

## Часть Г. Метрики Prometheus

В [src/utils/metrics.py](../../../src/utils/metrics.py) уже определён минимальный набор:

```python
outbound_events_total = Counter(
    "shermos_outbound_events_total",
    "Outbound events processed by dispatcher.",
    ["channel", "status"],
)
llm_call_duration_seconds = Histogram(
    "shermos_llm_call_duration_seconds",
    "Time spent in LLM calls.",
    ["status"],
    buckets=(0.5, 1, 2, 5, 10, 15, 20, 30, 60, 120),
)
worker_jobs_in_flight = Gauge(
    "shermos_worker_jobs_in_flight",
    "Number of jobs currently being processed by the worker.",
    ["queue"],
)
manager_notify_failures_total = Counter(
    "shermos_manager_notify_failures_total",
    "Failures when notifying managers (Telegram or WhatsApp).",
    ["channel"],
)
```

Если/когда подключим Prometheus — он будет скрейпить `/metrics` нашего API. Полезные дополнительные метрики, которые имеет смысл добавить:

| Имя | Тип | Назначение |
|------|-----|------------|
| `shermos_queue_length` | Gauge с `{queue}` | LLEN основных очередей по таймеру |
| `shermos_user_locks_total` | Gauge | количество активных `user:*` ключей |
| `shermos_outbox_pending_count` | Gauge | `count(*) FROM outbound_events WHERE status='new'` |
| `shermos_bridge_connected` | Gauge 0/1 с `{bot}` | статус подключения Baileys |
| `shermos_recover_stuck_jobs_total` | Counter | сколько джоб было реанимировано |

### Алёрты

| Условие | Что значит | Severity |
|---------|------------|----------|
| `outbox_pending_count > 50` за 5 мин | dispatcher не успевает или bridge упал | P2 |
| `queue:incoming LLEN > 100` за 5 мин | worker не успевает (LLM медленный?) | P2 |
| `recover_stuck_jobs_total` растёт за час | worker крашится мид-обработка | P1 |
| `bridge_connected == 0` дольше 60 сек | WhatsApp-канал лежит, клиенты не получают ответов | P1 |
| `llm_call_duration_seconds{status="timeout"} rate > 10%` | Gemini деградирует или мы упёрлись в rate limit | P2 |

P1 — поднимать ночью, P2 — посмотреть утром.

## В нашем проекте

- Логгер с JSON-форматом и SD priority: [src/utils/logger.py](../../../src/utils/logger.py)
- Текущие метрики: [src/utils/metrics.py](../../../src/utils/metrics.py)
- systemd-юниты, чьи логи смотрим: `scripts/systemd/shermos-*.service`
- Скрипт интеграционных тестов (для воспроизведения проблем): [scripts/test_integration.sh](../../../scripts/test_integration.sh)

См. также внешние материалы: [systemd-journald(8)](https://man7.org/linux/man-pages/man8/systemd-journald.service.8.html), [journalctl(1)](https://man7.org/linux/man-pages/man1/journalctl.1.html), [py-spy](https://github.com/benfred/py-spy), [Prometheus best practices](https://prometheus.io/docs/practices/naming/), [pg_stat_activity](https://www.postgresql.org/docs/current/monitoring-stats.html#MONITORING-PG-STAT-ACTIVITY-VIEW), [Redis SLOWLOG](https://redis.io/docs/latest/commands/slowlog/), Redis-внутренности уже разобраны в [redis-internals-1.md](../06-redis-queue/redis-internals-1.md).

!!! example "Что попробовать"
    Установка инструментов на сервере:

    ```bash
    ssh aws-shermos1-frankfurt

    # py-spy для профилирования Python
    pip install --user py-spy

    # btop (опционально, может не быть в стандартных репах)
    sudo apt install -y btop || sudo snap install btop

    # bpftrace для трейса ядра (потребуется для глав о syscalls)
    sudo apt install -y bpftrace
    ```

    Простой dashboard через скрипт (раз в 10 секунд):

    ```bash
    watch -n 10 '
      echo "=== queues ==="
      redis-cli LLEN queue:incoming
      redis-cli LLEN queue:processing:client
      echo "=== locks ==="
      redis-cli --scan --pattern "user:*" | wc -l
      echo "=== outbox pending ==="
      docker exec -i shermos_bot_postgres_1 psql -U shermos -d shermos_bot -tAc \
        "SELECT count(*) FROM outbound_events WHERE status=\"new\""
      echo "=== units ==="
      systemctl is-active shermos-api shermos-worker shermos-wa-client shermos-wa-manager
    '
    ```

    Снять flamechart воркера:

    ```bash
    sudo py-spy record -d 30 -o /tmp/worker.svg --pid $(pgrep -f run_worker.py | head -1)
    scp aws-shermos1-frankfurt:/tmp/worker.svg ~/Downloads/
    open ~/Downloads/worker.svg
    ```

    JSON-логи через `jq`:

    ```bash
    # Все ERROR за последний час
    journalctl -u shermos-worker --since "1 hour ago" -o cat \
      | jq 'select(.level == "ERROR")'

    # Распределение по типам сообщений
    journalctl -u shermos-worker --since "1 hour ago" -o cat \
      | jq -r '.message' | sort | uniq -c | sort -rn | head
    ```

## Контрольные вопросы

1. На что указывает рост `LLEN queue:incoming` при том, что `worker_jobs_in_flight` остаётся около нуля?
2. `journalctl -u shermos-worker -p err --since "1h ago"` показывает много ошибок типа `connection refused`. Какие три места могли отказать, и как их различить?
3. `py-spy dump` показывает, что воркер 80% времени стоит в `read()` от unix-socket Postgres. Это нормально или нет, и что делать дальше?
4. Что вы посмотрите в первую очередь, если `df -h /` показывает 95% занятости? В каком порядке будете чистить?
5. Алёрт «`bridge_connected == 0` 60+ секунд» — какие первые 3 команды на сервере, чтобы локализовать причину?
