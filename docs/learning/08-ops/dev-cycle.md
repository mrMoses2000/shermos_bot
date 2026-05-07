# Дев-цикл: git push → systemctl restart

## Что мы изучаем

В этой главе мы фиксируем **рабочий процесс**: как код из «отредактировал в редакторе» доходит до состояния «крутится на проде и обрабатывает реальных клиентов». В типовом enterprise-проекте этим занимается CI/CD: `git push` → CI билдит → CD катит на staging → ручная отмашка → катит на prod. У нас CI/CD намеренно нет — система маленькая, разработчик один, дополнительный слой автоматизации не окупается. Вместо этого есть **жёсткая ручная процедура из 6 шагов**, нарушение которой регулярно приводит к боли (раскатили без миграции, рестартанули не тот сервис, забыли пересобрать bridge).

Аудитория главы — системный программист, привыкший к Makefile/CMake/cargo: здесь покажем, как тот же дисциплинированный подход реализован без оркестрации, на голом git + ssh + systemd.

!!! note "Определения"
    **Деплой** в нашем смысле — это перенос исходников из локального репозитория на сервер (через `git pull`) плюс рестарт нужных systemd-юнитов. Никакой контейнерной репликации, никаких blue/green, никаких canary — мы заменяем процесс «на месте».

    **Migration** (`migrations/*.sql`) — идемпотентный SQL-скрипт, накатываемый ровно один раз. Имена нумерованные: `001_*.sql`, `002_*.sql` ... — порядок важен. Файл `_migrations` в БД хранит список применённых.

    **Фича-ветка (feature branch)** — короткоживущая ветка от стабильной базы под одну логически связную правку. Имена в стиле `fix/<scope>-<date>` или `feat/<scope>-<date>`.

    **Атомарный коммит** — одно изменение = один коммит. Цель: можно показать `git log -p`, по диффу понять, что сделано, и при необходимости откатить ровно эту правку через `git revert <sha>`.

## Часть А. 6-шаговый цикл

Источник истины — [REMEDIATION_PLAN.md](../../../REMEDIATION_PLAN.md), правило W-5. Кратко:

```mermaid
flowchart TB
    S1[1. Пишу код<br/>macbook /Users/mosesvasilenko/shermos-bot] --> S2[2. Прогоняю unit-тесты<br/>.venv/bin/python -m pytest -q]
    S2 -->|"что-то упало"| S3[3. Чиню]
    S3 --> S2
    S2 -->|"всё зелёное"| S4[4. git add файлами<br/>git commit; git push]
    S4 --> S5[5. На сервере: ssh + git pull<br/>+ pnpm/npm build где надо]
    S5 --> S6[6. systemctl restart нужных юнитов<br/>проверка журналов + integration tests]
    S6 -->|"что-то не работает"| S1
```

Подробнее по шагам.

### Шаг 1. Пишу код локально

Working directory: `/Users/mosesvasilenko/shermos-bot/`. Python 3.12 в `.venv` (создан один раз через `python3.12 -m venv .venv`, зависимости из [requirements.txt](../../../requirements.txt) поставлены через `pip install -r requirements.txt`). Редактор любой; CLAUDE.md и rules-файлы Claude — отдельная история.

Локально **не запускается Docker**. Это сознательное решение пользователя: на macbook нет потребности в полной интеграционной обвязке (Postgres + Redis + bridge), потому что:

1. Все интеграционные тесты гоняются на сервере, против настоящего Postgres + Redis.
2. Юнит-тесты используют моки/фикстуры (`tests/conftest.py`), не нуждаются в живых сервисах.
3. Запуск Docker на macbook — это дополнительная потребление RAM (Docker Desktop) и периодические `cannot connect to docker daemon`, которые не оправданы для нашего объёма.

### Шаг 2. Юнит-тесты

```bash
cd /Users/mosesvasilenko/shermos-bot
.venv/bin/python -m pytest -q
```

Конфигурация в [pyproject.toml](../../../pyproject.toml):

```toml
[tool.pytest.ini_options]
asyncio_mode = "auto"
testpaths = ["tests"]
pythonpath = ["."]
addopts = "-m 'not integration'"
markers = [
    "integration: requires real Postgres/Redis (run on server: bash scripts/test_integration.sh)",
]
```

`addopts = "-m 'not integration'"` означает: по умолчанию пропускаются тесты, помеченные `@pytest.mark.integration`. Их можно гонять только там, где есть живые БД — то есть на сервере.

Юнит-тесты у нас многочисленные: парсеры payload-ов, форматтеры цен, валидация actions от LLM, маршрутизация bridge → client/manager, сериализация Job, helpers для очередей. Все они используют моки asyncpg и redis-py.

### Шаг 3. Чиню падения

Стандартный цикл: смотрим traceback, фиксим, гоняем `pytest -k <имя_теста> -vv`. Когда конкретный тест зелёный — гоняем всё снова. К `git commit` подходим только когда `pytest -q` целиком зелёный.

### Шаг 4. Коммит и пуш

```bash
git status              # должны быть только релевантные изменения
git diff src/...        # ревью самих диффов
git add src/queue/worker.py tests/queue/test_worker.py
# НЕ git add -A: -A втягивает всё подряд, включая случайно сгенерированные файлы
git commit -m "fix(queue): 9.3 — handle BRPOP timeout without dropping job"
git push origin fix/queue-brpop-timeout-2026-05-04
```

Правила:

- Один шаг плана = один коммит. Не сливать «4 фикса разом».
- Сообщение коммита: `<type>(<scope>): <step ID или короткое описание>`. Привязка к плану — `9.3` это шаг из REMEDIATION_PLAN.md.
- Имена веток: `fix/<scope>-<date>` или `feat/<scope>-<date>`.

Ветки:

| Ветка | Назначение |
|-------|------------|
| `main` | Каноническая история (где все фичи в итоге сливаются) |
| `prod-snapshot-2026-05-04` | Релизный канал — на нём стоит сервер. Сюда сливаются проверенные feature-branches |
| `feat/...`, `fix/...` | Короткоживущие ветки под одну задачу |

### Шаг 5. Сервер: pull и build

```bash
ssh aws-shermos1-frankfurt
cd shermos_bot
git fetch
git checkout fix/queue-brpop-timeout-2026-05-04
# или git pull origin fix/queue-brpop-timeout-2026-05-04 если уже на ней
```

Если правки касались bridge:

```bash
cd whatsapp-bridge
pnpm build              # компилирует TypeScript в dist/
```

Если правки касались mini-app (CMS-фронт на Netlify):

```bash
cd mini-app
VITE_API_BASE_URL=https://<api-backend-url> npm run build
cd ..
netlify deploy \
  --dir=mini-app/dist \
  --site=121a8211-34a6-4f70-bc6e-a5fc4e261138 \
  --no-build --prod
```

Подробнее в [docs/DEPLOY_NETLIFY.md](../../../docs/DEPLOY_NETLIFY.md). Site ID `121a8211-34a6-4f70-bc6e-a5fc4e261138`, prod URL `https://shermos-mini-app-takoe.netlify.app`. Флаг `--no-build` принципиален: Netlify иначе попытается сбилдить сам в облаке, что нам не нужно — мы билдим локально с правильным `VITE_API_BASE_URL`.

Этот учебник, кстати, тоже Netlify-сайт (отдельный): `mkdocs build` → `docs/learning_site/` → `netlify deploy --dir=docs/learning_site --site=<другой-id>`.

### Шаг 6. Рестарт + проверка

Ниже подробная таблица «что менял → что рестартовать». Сначала команда:

```bash
sudo systemctl restart shermos-worker
systemctl is-active shermos-worker     # ожидаем: active
journalctl -u shermos-worker --since "1 min ago" --no-pager
```

Потом — функциональная проверка. Если правка касается ingress'а — отправляем тестовое сообщение в WhatsApp, смотрим в логах его прохождение. Если касается API — `curl http://127.0.0.1:9443/health`. Если касается миграций — проверяем в `psql`, что таблица/колонка появилась.

Финальная проверка для критичных правок — интеграционные тесты:

```bash
bash scripts/test_integration.sh
```

Скрипт ([scripts/test_integration.sh](../../../scripts/test_integration.sh)) делает SSH в сервер (если запускать с macbook) или запускается напрямую на сервере; устанавливает env-переменные `INTEGRATION_DB_DSN=...shermos_test` и `INTEGRATION_REDIS_URL=...db=15`, затем гоняет `pytest -m integration`. То есть тесты идут против **отдельной тестовой БД** `shermos_test` (не прод-`shermos_bot`) и **отдельного Redis namespace** (db=15, прод использует db=0). Изоляция от живых клиентских данных гарантирована конфигурацией.

## Часть Б. Карта unit'ов и что когда рестартовать

Пять systemd-юнитов:

| Unit | Описание | Где код |
|------|----------|---------|
| `shermos-api` | FastAPI на 127.0.0.1:9443 | `src/api/*`, `run_api.py` |
| `shermos-worker` | Воркер очереди + outbox + миграции при старте | `src/queue/*`, `src/llm/*`, `src/engine/*`, `src/db/*`, `run_worker.py` |
| `shermos-wa-client` | Bridge клиентского номера | `whatsapp-bridge/dist/*`, запускает Baileys на :3001 |
| `shermos-wa-manager` | Bridge менеджерского номера | те же исходники, отдельная сессия, :3002 |
| `shermos-tunnel` | cloudflared-туннель (внешний доступ к API) | конфиг systemd, не код проекта |

Что менял → что рестартовать:

| Изменено | Рестарт |
|----------|---------|
| `src/api/*`, `src/api/auth.py`, `routes_*.py` | `shermos-api` |
| `src/queue/*`, `src/llm/*`, `src/engine/*` | `shermos-worker` |
| `src/db/postgres.py`, `migrations/*.sql` | `shermos-worker` (миграции прогоняются на старте через `run_migrations`) |
| `src/bot/whatsapp_ingress.py` | `shermos-api` И `shermos-worker` (общий модуль) |
| `src/bot/whatsapp_sender.py` | `shermos-worker` (отправка идёт оттуда) |
| `whatsapp-bridge/**` | `pnpm build`, потом `shermos-wa-client` И `shermos-wa-manager` |
| `mini-app/**` | `npm run build` → `netlify deploy` (рестарт API не нужен — фронт на Netlify) |
| `requirements.txt` | `pip install -r requirements.txt` в `.venv`, потом перезапуск **всех** Python-юнитов |

Минимальный набор для типовой правки в LLM-промпте — только `shermos-worker`. Минимальный набор для правки в API-роуте — только `shermos-api`. Минимальный для правки bridge — `pnpm build` плюс оба `shermos-wa-*`.

## Часть В. Миграции

```python
# src/db/postgres.py:81
async def run_migrations(pool: asyncpg.Pool, migrations_dir: str = "migrations/") -> None:
    ...
    for sql_file in sorted(migrations_path.glob("*.sql")):
        applied = await conn.fetchrow(
            "SELECT 1 FROM _migrations WHERE filename=$1",
            sql_file.name,
        )
        if applied:
            continue
        ...
```

Логика простая: при старте worker (и любого процесса, который вызывает `run_migrations`) глобальный `pool` подключается к Postgres, читает таблицу `_migrations`, для каждого `migrations/NNN_*.sql` проверяет, был ли уже применён, и если нет — выполняет и записывает в `_migrations`.

Это значит:

- **Аддитивные миграции** (CREATE TABLE, ADD COLUMN NULL, CREATE INDEX CONCURRENTLY) безопасны: после `git pull && systemctl restart shermos-worker` миграция применится автоматически, простой нулевой.
- **Деструктивные миграции** (DROP COLUMN, DROP TABLE, ALTER COLUMN с потерей данных) опасны. Сценарий: код на проде ещё ожидает старую колонку, мы катим миграцию, которая её удаляет — текущие in-flight запросы падают. Правильный путь — двухфазный деплой:
    1. Деплой кода, который умеет работать и со старой, и с новой схемой.
    2. Миграция, которая убирает старую структуру.
    3. Деплой кода, который использует только новую структуру.
- Именование строго `001_`, `002_`, ..., чтобы `sorted(...glob('*.sql'))` давал детерминированный порядок.

## В нашем проекте

- pytest-конфиг и маркеры: [pyproject.toml](../../../pyproject.toml) (секция `[tool.pytest.ini_options]`)
- Скрипт интеграционных тестов: [scripts/test_integration.sh](../../../scripts/test_integration.sh)
- systemd-юниты: `scripts/systemd/shermos-*.service`
- Миграции: [src/db/postgres.py:81](../../../src/db/postgres.py) (`run_migrations`)
- Netlify-деплой mini-app: [docs/DEPLOY_NETLIFY.md](../../../docs/DEPLOY_NETLIFY.md)
- Деплой основной: [DEPLOY.md](../../../DEPLOY.md)
- Полный регламент: [REMEDIATION_PLAN.md](../../../REMEDIATION_PLAN.md), правила W-1..W-6

См. также: [Git documentation](https://git-scm.com/doc), [systemctl(1)](https://man7.org/linux/man-pages/man1/systemctl.1.html), [systemd.service(5)](https://man7.org/linux/man-pages/man5/systemd.service.5.html), [Netlify CLI](https://docs.netlify.com/cli/get-started/).

!!! example "Что попробовать"
    Полный сценарий: «правлю `src/queue/worker.py`, тестирую и деплою».

    На macbook:

    ```bash
    cd /Users/mosesvasilenko/shermos-bot

    # Шаг 1: правим код
    $EDITOR src/queue/worker.py

    # Шаг 2: юнит-тесты
    .venv/bin/python -m pytest -q
    # ожидаем: всё зелёное

    # Шаг 3: если упало — чиним, повторяем шаг 2

    # Шаг 4: коммит и пуш
    git status
    git diff src/queue/worker.py
    git add src/queue/worker.py tests/queue/test_worker.py
    git commit -m "fix(queue): handle race in stuck-job recovery"
    git push origin fix/queue-stuck-jobs-2026-05-05
    ```

    На сервере:

    ```bash
    ssh aws-shermos1-frankfurt
    cd shermos_bot

    # Шаг 5: подтянуть ветку
    git fetch
    git checkout fix/queue-stuck-jobs-2026-05-05

    # Шаг 6: рестарт нужного юнита (только worker — API не трогали)
    sudo systemctl restart shermos-worker
    systemctl is-active shermos-worker
    journalctl -u shermos-worker --since "1 min ago" --no-pager

    # Функциональная проверка: послать в WhatsApp реальное сообщение
    # из тестового номера и убедиться, что бот отвечает.

    # При желании — интеграционные тесты:
    bash scripts/test_integration.sh
    ```

    Если всё зелёное и бот отвечает корректно — мерджим ветку в `prod-snapshot-2026-05-04` через PR (или fast-forward), после этого `git pull origin prod-snapshot-2026-05-04` и снова рестарт.

## Контрольные вопросы

1. Что произойдёт, если на шаге 5 сделали `git pull`, но забыли рестартнуть `shermos-worker`?
2. Почему у нас нет CI/CD, который автоматически катил бы код при `git push`? Какие плюсы и минусы текущей ручной схемы?
3. Какая разница между `addopts = "-m 'not integration'"` и `addopts = "-m integration"`? Когда использовать `pytest -m integration` явно?
4. Допустим, миграция `010_drop_legacy_field.sql` ошибочно попала в `prod-snapshot-2026-05-04`, и `shermos-worker` её применил при рестарте. Как это откатить, если на проде уже идут запросы?
5. Какой минимальный набор юнитов нужно рестартнуть, чтобы пользователь увидел новую логику Gemini-промпта (правка только в `src/llm/prompt_builder.py`)?

## Дальше

[Мониторинг и логи](monitoring.md).
