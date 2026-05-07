# Bridge ↔ FastAPI: HTTP по loopback

## Что мы изучаем и зачем

Между `shermos-wa-client` (Node.js, Baileys) и `shermos-api` (Python, FastAPI) — обычный HTTP/1.1 без TLS, на `127.0.0.1`. Это сознательный компромисс: производительность мы получаем, безопасность поверх loopback держим через shared-secret в HTTP-заголовке. Эта глава разбирает, **почему** именно так, **что** мы выиграли и проиграли, что лежит в payload'ах в обе стороны, как реализована аутентификация и идемпотентность.

После чтения вы должны уверенно отвечать: «если злоумышленник получит shell на нашей машине, что он сможет, и от чего его остановит наш `X-Bridge-Secret`».

## Определения

!!! note "Ключевые понятия"
    **Loopback** — сетевой интерфейс `lo` ([drivers/net/loopback.c](https://github.com/torvalds/linux/blob/master/drivers/net/loopback.c)), обслуживающий пакеты в пределах одного хоста. Не использует драйвер NIC и не делает чексумы.
    
    **Keep-alive** — HTTP/1.1 опция держать TCP-соединение открытым между запросами для амортизации handshake. Включена по умолчанию в HTTP/1.1.
    
    **HMAC** — Hash-based Message Authentication Code. Подпись = `HMAC(key, message)` через хэш-функцию + два секретных ключа, выведенных из shared key. Спека — [RFC 2104](https://datatracker.ietf.org/doc/html/rfc2104). У нас **не настоящий HMAC**, а простой shared-secret в заголовке.
    
    **Timing-safe compare** — функция сравнения, которая всегда занимает одинаковое время независимо от того, где первый различающийся байт. Защита от timing-side-channel атак. В Python — `hmac.compare_digest`.

## Часть А. Trade-off: TLS или нет

### А.1. Что стоит TLS на loopback

Допустим, мы решили включить TLS. Что это будет стоить:

- **TLS handshake**: 2 round-trip'а (full TLS 1.3 — 1 RTT, но первый коннект всегда дороже из-за ASN.1-парсинга сертификата и асимметрии). На loopback это ~100–500 μs только на handshake (asymmetric crypto: RSA-2048 ~1ms, ECDSA-P256 ~300μs, плюс KDF, плюс парсинг сертификата).
- **Per-message cost**: AES-GCM в TLS-record layer, ~50–200 ns на килобайт payload'а.
- **Сертификаты**: где-то надо хранить, обновлять. Self-signed подходит, но всё равно нужен mutual trust.

Без TLS — round-trip на loopback примерно 50–200 μs (доминирует Python+FastAPI парсинг и asyncio, не сама сеть). То есть мы экономим **~5–15 ms на холодном коннекте** и **никаких заметных потерь** на горячем (keep-alive). На наших ~100 RPS пиковой нагрузки — экономия в среднем не критична, но и сложности добавлять не за чем.

### А.2. Что мы теряем

Без TLS:

1. **Нет защиты от snooping.** На loopback это не проблема: `tcpdump -i lo` требует root, и если у атакующего root — у него и так всё.
2. **Нет защиты от MITM.** На loopback MITM невозможен: пакет идёт через `loopback_xmit` напрямую из TX-очереди одного сокета в RX-очередь другого, минуя всё.
3. **Нет client-cert authentication.** Зато у нас есть HMAC через shared-secret.

### А.3. Граница доверия

Главное правило: `127.0.0.1:9443` **никогда не должен быть доступен извне**. У нас FastAPI стартует с `--host 127.0.0.1`, и nginx (если он есть) проксирует только публичные routes (`/api/*`, `/auth/*`, `/health`), а `/internal/*` — нет. Если каким-то образом порт 9443 окажется открыт наружу — атакующему останется только подобрать `BRIDGE_SHARED_SECRET`. Это уже плохо.

## Часть Б. Аутентификация: shared-secret

### Б.1. Реальная реализация

В `src/bot/whatsapp_ingress.py` (см. [src/bot/whatsapp_ingress.py](../../../src/bot/whatsapp_ingress.py)):

```python
def is_bridge_secret_valid(incoming_secret: str | None) -> bool:
    expected = settings.bridge_shared_secret
    if not expected:
        return False
    return hmac.compare_digest(incoming_secret or "", expected)
```

Это **constant-time string compare**. Внутри `hmac.compare_digest` (CPython реализация в `Modules/_operator.c`) идёт байт-байтовый XOR с накоплением результата в одну переменную, потом проверка `acc == 0`. Время выполнения зависит только от длины строк, не от их содержимого.

Поскольку имя называется `is_bridge_secret_valid`, его легко перепутать с настоящим HMAC. По факту это **не HMAC** — это сравнение секрета как Bearer-токена. Mы не подписываем тело запроса, мы просто проверяем, что в заголовке `X-Bridge-Secret` лежит ожидаемая строка.

### Б.2. Что это даёт и не даёт

Что **даёт**:

- Защита от любого процесса на машине, у которого нет доступа к `.env`. Например, бывшая Telegram-интеграция была удалена, но если бы какой-то старый код остался и попытался дёрнуть `/internal/whatsapp/inbound` без секрета — получил бы 401.
- Защита от случайного (не атакующего) скана локальной сети, если порт всё-таки оказался открыт.

Что **не даёт**:

- **Защиту от MITM** на пути bridge → API. Но MITM на loopback физически невозможен (см. выше).
- **Целостность тела запроса**. Если бы канал был не loopback, кто-то посередине мог бы подменить `text` в payload, и API бы ничего не заметило. Настоящий HMAC по схеме `HMAC-SHA256(secret, body)` решал бы это, но нам не нужно — на loopback нет посредника.
- **Replay-protection.** Если кто-то записал валидный запрос и проиграл его повторно — пройдёт. Но тут нас спасает идемпотентность по `external_id` (см. ниже).

### Б.3. Timing side-channel — критично ли

Если бы `is_bridge_secret_valid` использовало `==` (наивное сравнение), Python бы возвращал из сравнения раньше при первом несовпадении. Атакующий, способный измерять время ответа сервера с микросекундной точностью, мог бы по байтам подбирать секрет (`Aaaaa`, `Baaaa`, …, `Zaaaa` — какой возвращает чуть позже?). На локальной машине это фантастика; через сеть — теоретически возможно при тысячах попыток.

У нас стоит `compare_digest` — атака закрыта. Хорошо.

## Часть В. Контракт Bridge → API

POST `http://127.0.0.1:9443/internal/whatsapp/inbound`

Заголовки:
- `Content-Type: application/json`
- `X-Bridge-Secret: <secret>`

Body (формирует [whatsapp-bridge/src/lib/baileys-client.ts](../../../whatsapp-bridge/src/lib/baileys-client.ts), парсит [src/bot/whatsapp_ingress.py](../../../src/bot/whatsapp_ingress.py:114)):

```json
{
  "external_id": "ABCDEF1234567890",
  "phone_e164": "996555111222",
  "external_chat_id": "996555111222@s.whatsapp.net",
  "text": "Здравствуйте, хочу замер",
  "msg_type": "text",
  "bridge_role": "client",
  "callback_data": "",
  "media_path": null,
  "media_mime": null,
  "raw": { "key": { "id": "...", "fromMe": false, "remoteJid": "..." }, "..." : "..." }
}
```

Обязательные:
- `external_id` — id WhatsApp-сообщения. **Главный ключ идемпотентности.** Если bridge повторит запрос с тем же `external_id`, на стороне API сработает `processed_updates`-UNIQUE.
- `external_chat_id` или из `phone_e164` мы сами достроим JID.

Опциональные:
- `text` — пустая строка для медиа без caption.
- `msg_type` — `text`/`image`/`document`/`voice`/`callback_query`/`command`. Default — `text`.
- `bridge_role` — `client` или `manager`. Влияет на routing очереди.
- `callback_data` — для interactive button reply.
- `media_path` — путь к скачанному файлу на хосте (если bridge скачал медиа).
- `raw` — оригинальный Baileys-объект для аудита.

Логика после приёма — см. [src/bot/whatsapp_ingress.py:enqueue_whatsapp_inbound](../../../src/bot/whatsapp_ingress.py): нормализация phone, выбор очереди (`queue:incoming` для клиентов, `queue:manager` для менеджеров), `mark_external_update_received` (UNIQUE), `insert_inbound_event`, `enqueue_job`.

Ответ:
```json
{ "ok": true, "queued": true, "duplicate": false, "update_id": 1234567890123456789 }
```

или (на дубль):
```json
{ "ok": true, "queued": false, "duplicate": true, "update_id": 1234567890123456789 }
```

API всегда возвращает `200 OK` для валидного запроса. `401` — секрет неверен. `403` — отказ по бизнес-правилу. `500` — внутренняя ошибка (тогда bridge будет ретраить).

## Часть Г. Контракт API → Bridge

POST `http://127.0.0.1:3001/send` (для клиента) или `:3002/send` (для менеджера).

Реализация — [src/bot/whatsapp_sender.py:_post_json](../../../src/bot/whatsapp_sender.py):

```python
async def _post_json(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
    headers = {"X-Bridge-Secret": settings.bridge_shared_secret}
    async with self._require_session().post(self._url(path), json=payload, headers=headers) as response:
        ...
```

Body (`send_message`):

```json
{
  "to": "996555111222",
  "idempotency_key": "uuid4-string",
  "text": "Здравствуйте! Я понял, что вы хотите замер...",
  "interactive": {
    "type": "buttons",
    "buttons": [{"id": "yes", "title": "Да"}, {"id": "no", "title": "Нет"}]
  }
}
```

Body (`send_photo`):

```json
{
  "to": "996555111222",
  "idempotency_key": "uuid4",
  "text": "Вот рендер",
  "media": {
    "type": "image",
    "path": "/var/lib/shermos/renders/abc.png",
    "caption": "Вот рендер"
  }
}
```

Bridge принимает на [whatsapp-bridge/src/routes/send.ts](../../../whatsapp-bridge/src/routes/send.ts) — там читается `to`, ремаппится в JID (`to + "@s.whatsapp.net"`), вызывается `sock.sendMessage(jid, content)`. Возвращается `{ message_id }`, наша сторона сохраняет его в `outbound_events.external_message_id`.

`idempotency_key` сейчас используется для логирования и трассы. Реальная дедупликация — через UNIQUE-индекс на `outbound_events` в Postgres.

## Часть Д. HTTP/1.1 keep-alive

### Д.1. Что это

При обычном HTTP/1.0 каждый запрос — новый TCP-коннект. После ответа сервер закрывает соединение. Для частых запросов это дорого: TCP-handshake — это 1 RTT (`SYN`, `SYN-ACK`, `ACK` — три пакета), плюс выделение `struct sock`, плюс `TIME_WAIT` на закрытом конце.

В HTTP/1.1 по умолчанию (без явного `Connection: close`) соединение остаётся открытым после ответа. Клиент может слать следующий запрос по тому же TCP-сокету. Заголовки:

- `Connection: keep-alive` — клиент явно просит держать (но в /1.1 это уже умолчание).
- `Keep-Alive: timeout=5, max=1000` — сервер сообщает: «держу до 5 секунд idle, максимум 1000 запросов».

### Д.2. У нас

`aiohttp.ClientSession()` (см. [src/bot/whatsapp_sender.py](../../../src/bot/whatsapp_sender.py)) держит **пул соединений**. На каждый POST `/send` берётся свободное из пула или открывается новое. Сессия живёт всё время процесса. Cold-connect случается только при перезапуске worker'а или bridge'а.

В обратном направлении (Node.js → Python) — Node.js HTTP-клиент тоже умеет keep-alive через `http.Agent({ keepAlive: true })`. Baileys/Express не делают здесь ничего особенного, но при правильно настроенном агенте получаем ту же экономию.

### Д.3. Сколько это стоит

- TCP handshake на loopback: ~10–30 μs (всё в одном ядре, но всё ещё через ip_local_out + ip_local_deliver).
- Первый запрос на коннект: ~100–500 μs (DNS-кэш, syscall'ы).
- Последующий запрос на том же коннекте: ~50–150 μs (доминирует Python+FastAPI парсинг JSON).

При 100 RPS экономия не катастрофическая, но при ~1000 RPS уже ощущается.

## Часть Е. Идемпотентность

Идемпотентность построена на трёх уровнях:

### Е.1. На ingress

В [src/bot/whatsapp_ingress.py](../../../src/bot/whatsapp_ingress.py) первый шаг — `mark_external_update_received(channel="whatsapp", external_id=external_id)`. На стороне Postgres это `INSERT ... ON CONFLICT (channel, external_id) DO NOTHING RETURNING ...`. Если запись уже была — возвращаем `duplicate: true` без enqueue.

Если bridge перезапустился (Baileys получил то же сообщение от Meta дважды — бывает), мы не положим его в очередь повторно.

### Е.2. На обработке

В [src/queue/worker.py:430](../../../src/queue/worker.py) перед обработкой:

```python
existing_status = await postgres.get_update_status(pg_pool, job.update_id)
if existing_status in ("completed", "failed"):
    logger.info("skipping_already_processed", ...)
    return
await postgres.mark_update_status(pg_pool, job.update_id, "processing")
```

Если воркер забрал из processing-очереди задачу, которая уже была отработана (recovery после crash), мы её игнорируем.

### Е.3. На send

Bridge при `sock.sendMessage` использует `messageId`, генерируемый Baileys. Если та же `idempotency_key` приходит дважды — Baileys на своей стороне не дедуплицирует, но WhatsApp-сервер может (там есть свои механизмы). Мы дополнительно полагаемся на `outbound_events.idempotency_key` UNIQUE на Postgres-стороне (если бы решили перепосылать одно и то же).

## Часть Ж. Под капотом — что видит ядро

Когда bridge делает POST на `/internal/whatsapp/inbound`:

```mermaid
sequenceDiagram
    participant B as Node.js (bridge)
    participant K as kernel (lo)
    participant U as uvicorn (FastAPI)
    
    B->>K: send(fd, "POST /internal/...\r\n...", N)
    K->>K: tcp_sendmsg → loopback_xmit
    K->>K: skb из TX-очереди → RX-очередь fd_other
    K->>U: sock_def_readable → ep_poll_callback → wake epoll
    U->>U: epoll_wait return
    U->>U: recvfrom + парсинг HTTP
    U->>U: handler whatsapp_inbound
    U->>K: send(fd, "HTTP/1.1 200 OK\r\n{...}", M)
    K->>K: симметрично обратно
    K->>B: epoll_wait wakeup в bridge'е
```

Подробнее этот путь — в [главе путь пакета](../02-os-and-network/packet-journey.md#loopback-fast-path). Loopback пропускает множество шагов: нет драйвера NIC, нет MSI-X, нет NAT, нет conntrack. Чексумы помечаются как «не нужны». Это и даёт нам микросекундный round-trip.

## Часть З. Нагрузка и latency

В нормальном режиме у нас:

- **RPS**: пиково ~10 запросов в секунду в обоих направлениях, среднее — единицы.
- **p50 latency** (bridge → API → 200 OK): ~5 ms (доминирует Postgres `INSERT` в `inbound_events`).
- **p99 latency**: ~30 ms (если Postgres под нагрузкой или внутренний lock).
- **Network-time** в этой latency: ~200 μs total (50 μs в каждую сторону).

То есть сам сетевой layer — не bottleneck. Если хочется быстрее — оптимизируйте Postgres-INSERT, не сеть.

## В нашем коде

| Что | Где |
|-----|-----|
| Endpoint POST inbound | [src/api/routes_whatsapp.py](../../../src/api/routes_whatsapp.py) |
| Secret-проверка | [src/bot/whatsapp_ingress.py:is_bridge_secret_valid](../../../src/bot/whatsapp_ingress.py) |
| Сборка Job и LPUSH | [src/bot/whatsapp_ingress.py:enqueue_whatsapp_inbound](../../../src/bot/whatsapp_ingress.py) |
| HTTP-клиент к bridge | [src/bot/whatsapp_sender.py](../../../src/bot/whatsapp_sender.py) |
| Bridge HTTP-сервер | [whatsapp-bridge/src/index.ts](../../../whatsapp-bridge/src/index.ts) |
| Bridge `/send` | [whatsapp-bridge/src/routes/send.ts](../../../whatsapp-bridge/src/routes/send.ts) |
| Bridge `/pair` | [whatsapp-bridge/src/routes/pair.ts](../../../whatsapp-bridge/src/routes/pair.ts) |
| Bridge → API client | [whatsapp-bridge/src/lib/baileys-client.ts](../../../whatsapp-bridge/src/lib/baileys-client.ts) |

## Что попробовать

!!! example "Команды на проде"
    ```bash
    # 1) Сэмулировать запрос от bridge с правильным секретом
    curl -i -X POST http://127.0.0.1:9443/internal/whatsapp/inbound \
      -H "X-Bridge-Secret: $BRIDGE_SHARED_SECRET" \
      -H "Content-Type: application/json" \
      -d '{"external_id":"test_'"$(date +%s)"'",
           "phone_e164":"996500000000",
           "external_chat_id":"996500000000@s.whatsapp.net",
           "text":"hi",
           "bridge_role":"client",
           "msg_type":"text"}'
    
    # 2) Тот же запрос с неправильным секретом — должен 401
    curl -i -X POST http://127.0.0.1:9443/internal/whatsapp/inbound \
      -H "X-Bridge-Secret: wrong" \
      -H "Content-Type: application/json" \
      -d '{}'
    
    # 3) Trace одного полного раунда (запустите curl выше в другом окне)
    sudo tcpdump -i lo -n -c 20 -A 'port 9443'
    
    # 4) Какие сокеты на 9443 живут
    sudo ss -tnp | grep 9443
    
    # 5) Посмотреть keep-alive живых соединений
    sudo ss -tnp state established '( sport = :9443 or dport = :9443 )'
    
    # 6) Ответ от bridge — здоровье
    curl -s http://127.0.0.1:3001/healthz
    
    # 7) Послать тестовое сообщение через bridge (требует, чтобы получатель был в WhatsApp!)
    curl -X POST http://127.0.0.1:3001/send \
      -H "X-Bridge-Secret: $BRIDGE_SHARED_SECRET" \
      -H "Content-Type: application/json" \
      -d '{"to":"996500000000","text":"тест"}'
    ```

## Контрольные вопросы

1. Что случится, если в `.env` изменить `BRIDGE_SHARED_SECRET` только на одной стороне (только в API или только в bridge)?
2. Если злоумышленник имеет shell на машине от имени `ubuntu`, защитит ли его HMAC от инъекции inbound-сообщений? А если от имени другого пользователя без доступа к `.env`?
3. Чем `127.0.0.1:9443` отличается от `0.0.0.0:9443` в плане безопасности?
4. Если bridge упал между POST и получением ответа, и потом перезапустился — что предотвратит дубль на нашей стороне?
5. Почему мы не используем настоящий HMAC-of-body (`HMAC-SHA256(secret, request_body)`) вместо просто секрета в заголовке?
