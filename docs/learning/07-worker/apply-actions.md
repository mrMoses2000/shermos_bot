# apply_actions — разветвление

## Что мы изучаем

`apply_actions` в [src/llm/actions_applier.py:79](../../../src/llm/actions_applier.py) — это **исполнительный движок** наших LLM-ответов. После того как Gemini вернул JSON и мы его распарсили в `ActionsJson`, эта функция превращает декларативные «действия» в реальные эффекты: создаёт 3D-рендер, считает цену, записывает на замер, обновляет профиль клиента, патчит state-machine. Здесь — построчный разбор всех её ветвей, побочных эффектов, и того, что произойдёт, если что-то посередине упадёт.

Это вторая по сложности функция проекта (после `process_client_job`). Понимание её устройства — обязательно, чтобы безопасно добавлять новые типы действий.

## Определения

!!! note "Ключевые понятия"
    **`ActionsJson`** ([src/models.py:102](../../../src/models.py)) — Pydantic-модель: `reply_text: str` плюс `actions: Optional[dict]`. Поле `actions` — **словарь**, не список! Это значит, в одном ответе может быть **по одному** action каждого типа, не несколько.
    
    **Action type** — ключ в `actions`-dict. Известные типы: `render_partition`, `schedule_measurement`, `update_measurement`, `update_client_profile`, `cancel_order`, `state_patch`. Каждый имеет свою Pydantic-модель валидации.
    
    **State patch** — частичное обновление `conversation_state` ({mode, step, collected_params}). Накладывается на текущий state в конце `apply_actions`.
    
    **Render draft** — запись в таблице `orders` со статусом `rendering`. Если LLM второй раз попросил render с теми же параметрами — мы переиспользуем draft, не делаем повторный рендер.

## Часть А. Структура ActionsJson

В [src/models.py](../../../src/models.py) `ActionsJson` устроен очень просто:

```python
class ActionsJson(BaseModel):
    reply_text: str = Field(min_length=1, max_length=4000)
    actions: Optional[dict] = None
```

`actions` — `dict`, не `list`. Это нарочно: тип действия лежит как **ключ**, а параметры — как значение:

```json
{
  "reply_text": "Готовлю рендер...",
  "actions": {
    "render_partition": {
      "shape": "straight",
      "height": 2500,
      "width_a": 2000,
      "glass_type": "1",
      "rows": 1, "cols": 2
    },
    "state_patch": {"mode": "rendering"}
  }
}
```

Из-за этой формы **в одном ответе нельзя дважды отрендерить**: ключ один на тип. Это упрощает логику и позволяет писать защиты вроде «если есть schedule_measurement, не рендерим».

## Часть Б. Полный список action-типов

| Action | Pydantic | Что делает | Запись в БД |
|--------|----------|------------|-------------|
| `render_partition` | `RenderPartitionAction` (40+ полей) | Рендер 3D + расчёт цены + создание order | `orders` (через `create_order`), `outbound_events` (уведомление менеджерам) |
| `schedule_measurement` | `ScheduleMeasurementAction` | Запись на замер | `measurements`, `outbound_events` (менеджерам) |
| `update_measurement` | `UpdateMeasurementAction` | Изменить уже созданный замер (адрес, время и т. д.) | `measurements` (UPDATE) |
| `update_client_profile` | `UpdateClientProfileAction` | Обновить имя/телефон/адрес клиента | `clients` (UPDATE) |
| `cancel_order` | (нет модели — по факту просто triggered) | Отменить текущий рендер-черновик | `orders.status='cancelled'`, очистка измерительных полей в state |
| `state_patch` | `StatePatch` | Обновить `conversation_state` (mode/step/collected_params) | `conversation_states` (UPSERT) — делается **в самом конце**, после всех остальных |

## Часть В. Поток выполнения

```mermaid
flowchart TB
    START[apply_actions called]
    START --> CHECK{actions empty?}
    CHECK -->|yes| RET0[return result]
    CHECK -->|no| MERGE[merge collected_params:<br/>current ⊕ patch]
    MERGE --> GUARDS{schedule_measurement +<br/>mode mismatch?}
    GUARDS -->|yes| DROP[удалить из actions,<br/>warning лог]
    GUARDS -->|no| LOAD[Load rendered_draft<br/>если render или schedule]
    DROP --> LOAD
    LOAD --> CANCEL{cancel_order?}
    CANCEL -->|yes| ABANDON[abandon_current_order_draft +<br/>очистка collected_params]
    CANCEL -->|no| PROFILE
    ABANDON --> PROFILE{update_client_profile?}
    PROFILE -->|yes| UPDC[postgres.update_client]
    PROFILE -->|no| RENDER
    UPDC --> RENDER{render_partition?}
    RENDER -->|есть| RENDERFLOW[validate, reuse if same,<br/>else: render+price+order]
    RENDER -->|нет| SCHED
    RENDERFLOW --> SCHED{schedule_measurement?}
    SCHED -->|есть| SCHEDFLOW[validate fields,<br/>schedule_measurement,<br/>notify managers]
    SCHED -->|нет| UPDM
    SCHEDFLOW --> UPDM{update_measurement?}
    UPDM -->|есть| UPDMFLOW[update_measurement]
    UPDM -->|нет| FSMTRANS
    UPDMFLOW --> FSMTRANS[apply state_patch:<br/>проверка is_valid_transition]
    FSMTRANS --> END[return result dict]
```

Ключевые наблюдения:

1. **Порядок ветвей фиксирован** в коде: cancel → update_profile → render → schedule → update_measurement → state_patch. Это важно: например, `update_client_profile` гарантированно обработается до `schedule_measurement`, так что данные клиента уже актуальные.
2. **state_patch применяется в конце** через FSM-валидацию. Если LLM попросил mode `idle → rendering` после успешного рендера — переход разрешён; если попросил недопустимый — игнорируется с warning.
3. **Все действия — best-effort, кроме schedule_measurement.** В `schedule_measurement` мы кидаем `ValueError`, если не хватает обязательных полей (имя/телефон/адрес/дата/время) — пользователь увидит это как сообщение об ошибке.

## Часть Г. Render-pipeline в подробностях

Самый сложный из action'ов. Шаги в [src/llm/actions_applier.py:154-271](../../../src/llm/actions_applier.py):

### Г.1. Suppression

```python
if suppress_render_for_measurement:
    result["render_suppressed"] = True
```

Если в том же ответе пришёл `schedule_measurement` и текущий режим `rendering` или `scheduling` — рендер блокируется. Логика: «клиент уже видел рендер, теперь записывается на замер, не нужно повторять рендер».

### Г.2. Reuse existing draft

```python
existing_order = _order_from_rendered_draft(rendered_draft)
normalized = merge_render_params(merged_collected, actions.actions["render_partition"])
missing = missing_render_params(normalized)
```

Если уже был рендер для этого `chat_id` (есть `rendered_order_id` в `collected_params._rendered_order_id`), и параметры не изменились — мы **не делаем повторный рендер**, а возвращаем тот же order. Это важная оптимизация: pyrender жрёт CPU, и если LLM просто переспросил «вот мой рендер?» — мы отвечаем тем же.

Сравнение полей:

```python
for key in RenderPartitionAction.model_fields.keys():
    curr_val = normalized_current.get(key)
    old_val = old_details.get(key)
    if curr_val != old_val and str(curr_val) != str(old_val):
        is_reusable = False
        break
```

Идём по всем полям `RenderPartitionAction` (40+!): `shape`, `height`, `width_a`, `glass_type`, `rows`, `cols`, и кучка опциональных. Если хоть одно отличается — рендерим заново.

### Г.3. Missing params guard

```python
if missing:
    result["render_missing_params"] = missing
```

Если LLM попросил рендер, но не хватает полей (например, `width_a=null`), мы не падаем — просто помечаем `render_missing_params` и идём дальше. Worker не увидит исключения, но и рендера не будет; на следующем шаге диалога LLM должен спросить недостающее.

### Г.4. Действительный рендер

```python
draft = await postgres.get_active_order_draft(pg_pool, chat_id)
if draft:
    request_id = draft["request_id"]
else:
    request_id = str(uuid4())

await postgres.upsert_order_draft(pg_pool, chat_id, normalized, status="rendering", request_id=request_id)
await pricing_cache.reload(pg_pool)
render_result = await render_partition(params, request_id, settings)
```

Сначала берём (или создаём) `request_id` через UUID4. Потом сохраняем draft в `orders` со статусом `rendering` — на случай, если pyrender упадёт или зависнет. Перезагружаем pricing_cache (кэш цен — отдельный модуль, [src/engine/pricing_cache.py](../../../src/engine/pricing_cache.py)). Запускаем `render_partition` — это вызов pyrender + trimesh, генерирует PNG-файлы в `data/gallery/<request_id>/`.

`render_partition` ([src/engine/render_engine.py](../../../src/engine/render_engine.py)) внутри:
- валидирует параметры через [src/render/validators.py](../../../src/render/validators.py),
- вызывает процедурную геометрию из [src/render/create_partition.py](../../../src/render/create_partition.py) — это файл на ~46k строк, который генерирует triangulated mesh для нашей перегородки,
- передаёт mesh в [pyrender](https://github.com/mmatl/pyrender) для оффскрин-рендера,
- сохраняет результат через [trimesh](https://github.com/mikedh/trimesh)/PIL.

Ресурсные характеристики: один рендер ~200–500 мс mesh + 1–3 секунды rasterization, ~50 MB пиковой памяти.

### Г.5. Calculate price

```python
price = calculate_price(
    shape=normalized["shape"], height=..., width_a=..., 
    glass_type=..., frame_color=..., rows=..., cols=...,
    add_handle=..., partition_type=..., matting=..., complex_pattern=...,
    cache=pricing_cache,
)
```

[src/engine/pricing_engine.py](../../../src/engine/pricing_engine.py) `calculate_price` берёт справочник цен (загруженный кэш) и считает `total_price` исходя из площади стекла, длины рамы, наличия ручки, типа матирования. Возвращает `{total_price: 12450, currency: "KGS", breakdown: {...}}`.

### Г.6. Create order + notify managers

```python
order = await postgres.create_order(pg_pool, request_id=..., details_json=..., 
                                     render_paths=..., price=...)
await postgres.mark_active_order_draft_rendered(pg_pool, chat_id, request_id)

for manager_phone in settings.manager_whatsapp_numbers_list:
    await postgres.insert_outbound_event(
        pg_pool,
        chat_id=int(manager_phone),
        external_chat_id=f"{manager_phone}@s.whatsapp.net",
        reply_text=_new_order_text,
        bot_type="manager",
        idempotency_key=f"new_order:{request_id}:{manager_phone}",
    )
```

Создаём финальную запись в `orders`, помечаем draft как «отрендеренный». Шлём уведомления **каждому менеджеру** (через outbox, не напрямую). `idempotency_key=new_order:{request_id}:{manager_phone}` гарантирует, что повторный заход в `apply_actions` не отправит дубль (UNIQUE constraint в `outbound_events`, см. [locks-and-idempotency](../06-redis-queue/locks-and-idempotency.md)).

## Часть Д. Schedule_measurement

[src/llm/actions_applier.py:272-340](../../../src/llm/actions_applier.py):

```python
missing_measurement_fields = _missing_measurement_fields(merged_collected)
if missing_measurement_fields:
    raise ValueError(f"Чтобы записать на замер, мне нужно уточнить: {', '.join(...)}.")

params = ScheduleMeasurementAction(**_measurement_state_payload(merged_collected))
```

В отличие от рендера, здесь **бросаем ValueError**, если не хватает полей. `process_client_job` ловит и подменяет `reply_text` на сообщение об ошибке.

Дальше:

```python
await postgres.update_client(pg_pool, chat_id, name=..., phone=..., address=...)

measurement = await schedule_measurement(
    pool=pg_pool, chat_id=chat_id,
    date=params.date, time=params.time,
    client_name=params.client_name, phone=params.phone, address=params.address,
    timezone=settings.timezone,
    order_request_id=...,
)
```

Сначала обновляем профиль клиента (вдруг изменился телефон/имя). Потом — `schedule_measurement` ([src/engine/measurement_service.py](../../../src/engine/measurement_service.py)) делает:

1. Парсит `date`/`time` строки в datetime в нашей TZ (Asia/Bishkek).
2. Проверяет конфликт слотов через `SELECT FOR UPDATE` на `measurements` для этой даты/времени.
3. Если занято — кидает `ValueError("Время уже занято, выберите другое")`.
4. Иначе — `INSERT INTO measurements (...) VALUES (...)` со статусом `pending_confirmation`.
5. Заводит таймер auto-confirm на 15 минут (через `_measurement_auto_confirm_loop` в воркере).

После — `system_collected_patch["_measurement_id"] = measurement_id` — запоминаем id в state, чтобы на следующем шаге `update_measurement` мог его найти без LLM-вспоминания.

И — уведомление менеджерам (через outbox, опять с `idempotency_key`).

## Часть Е. State patch и FSM

```python
patched_state = await postgres.upsert_conversation_state(
    pg_pool, chat_id, mode=requested_mode, step=..., collected_params=...,
)
```

`conversation_state` — наш FSM, в каком режиме диалог. Возможные `mode`:

- `idle` — обычный разговор
- `collecting` — собираем параметры перегородки
- `rendering` — отрендерили, ждём подтверждения
- `confirming` — клиент подтвердил, ждём решения
- `scheduling` — записываемся на замер

Переходы валидируются через `is_valid_transition` ([src/engine/fsm.py](../../../src/engine/fsm.py)). LLM может попросить `idle → scheduling` напрямую — но если из текущего режима это не разрешено, мы выкидываем переход с warning.

## Часть Ж. Что бывает на ошибках

| Где упало | Что происходит | Что увидит клиент |
|-----------|---------------|-------------------|
| pyrender в `render_partition` | exception → пробрасывается в `process_client_job` → ловится try/except, ставится `update_status='failed'` | «Извините, произошла ошибка. Попробуйте ещё раз.» |
| pricing_cache.reload — Postgres timeout | exception → то же | то же |
| schedule_measurement — конфликт слота | `ValueError` → `process_client_job` подменяет reply_text | «Время уже занято, выберите другое.» |
| update_client.update_client — пустые поля | без эффекта (валидация на входе) | ничего |
| state_patch.is_valid_transition false | warning, переход игнорируется | без эффекта |

Render-draft в `orders` остаётся в состоянии `rendering`, если упало в середине. На следующий заход (если есть) — переиспользуется через reuse-логику Г.2.

## В нашем проекте

| Что | Где |
|-----|-----|
| Главная функция | [src/llm/actions_applier.py:79](../../../src/llm/actions_applier.py) |
| Pydantic-модели actions | [src/models.py:31-104](../../../src/models.py) |
| Render engine | [src/engine/render_engine.py](../../../src/engine/render_engine.py) |
| 3D геометрия | [src/render/create_partition.py](../../../src/render/create_partition.py) (~46k строк) |
| Pricing | [src/engine/pricing_engine.py](../../../src/engine/pricing_engine.py), [src/engine/pricing_cache.py](../../../src/engine/pricing_cache.py) |
| Measurement service | [src/engine/measurement_service.py](../../../src/engine/measurement_service.py) |
| FSM transitions | [src/engine/fsm.py](../../../src/engine/fsm.py) |

## Что попробовать

!!! example "Видеть apply_actions в действии"
    ```bash
    # Видеть, какие actions сейчас выполняются
    journalctl -u shermos-worker -f -o cat | jq 'select(.message | startswith("apply_actions") or contains("render"))'

    # Размер кэша рендеров (PNG-файлы)
    sudo du -sh /home/ubuntu/shermos_bot/data/gallery
    ls /home/ubuntu/shermos_bot/data/gallery | wc -l

    # Последние orders за сутки
    docker exec -i shermos_bot_postgres_1 psql -U shermos -d shermos_bot -c \
      "SELECT request_id, chat_id, status, (price->>'total_price')::numeric AS price 
       FROM orders WHERE created_at > now() - interval '24h' 
       ORDER BY created_at DESC LIMIT 10;"

    # Активные measurement-записи
    docker exec -i shermos_bot_postgres_1 psql -U shermos -d shermos_bot -c \
      "SELECT id, chat_id, scheduled_time, status FROM measurements 
       WHERE status IN ('pending_confirmation', 'confirmed') 
       ORDER BY scheduled_time;"

    # Reuse-кэш в conversation_states
    docker exec -i shermos_bot_postgres_1 psql -U shermos -d shermos_bot -c \
      "SELECT chat_id, mode, collected_params->'_rendered_order_id' AS reuse_key
       FROM conversation_states WHERE collected_params ? '_rendered_order_id';"
    ```

## Контрольные вопросы

1. Если LLM вернул `render_partition` с `width_a=0` (валидное по Pydantic float, но бессмысленно) — что произойдёт?
2. Чем отличается `schedule_measurement` от `update_measurement` на уровне БД? Когда LLM должен использовать какой?
3. Может ли в одном `ActionsJson` быть `cancel_order` + `render_partition` одновременно? Что произойдёт?
4. Если pyrender упал на 10-й секунде из 15 — останется ли что-то в `data/gallery/`? Что в `orders`?
5. Почему `notify managers` идёт через outbox, а не через прямой `sender.send_message`?

## Дальше

[Gemini CLI как subprocess: fork/exec, pipes, FD](gemini-subprocess.md).
