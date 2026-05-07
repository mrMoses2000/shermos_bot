# Baileys и WhatsApp Web protocol

## Что мы изучаем и зачем

Без Baileys ничего бы не было: у Meta нет публичного API для WhatsApp, и любой бот, который вы видели в WhatsApp за последние пять лет, либо использует [WhiskeySockets/Baileys](https://github.com/WhiskeySockets/Baileys) (или его форк), либо платит за WhatsApp Cloud API. Мы выбрали Baileys: он даёт нам полную программную свободу при цене «может сломаться при следующем апдейте Meta». Эта глава — про то, как именно Baileys держит коннект, что значит «pairing», что лежит в Redis под ключом `baileys:auth:creds`, и как наш `whatsapp-bridge` склеивает Baileys-события с REST-API.

Цель: после чтения вы должны понимать, что произойдёт, если в ноль удалить ключи `baileys:auth:*`, и почему мы не можем «просто послать HTTP к WhatsApp».

## Определения

!!! note "Ключевые понятия"
    **Baileys** — npm-пакет [@whiskeysockets/baileys](https://github.com/WhiskeySockets/Baileys). TypeScript-клиент WhatsApp Web. Реверс-инжиниринг публичного web-клиента WhatsApp. У Meta нет одобрения, поэтому интерфейс протокола не задокументирован.
    
    **Signal Protocol** — End-to-End encryption protocol (Double Ratchet, X3DH). Публикация — [Open Whisper Systems / Signal Foundation](https://signal.org/docs/). Используется в Signal, WhatsApp, Facebook Messenger Secret Conversations.
    
    **Noise Protocol Framework** — общий фреймворк для построения handshake-протоколов: [noiseprotocol.org](https://noiseprotocol.org/). WhatsApp использует pattern `XX_25519_AESGCM_SHA256` для первичного TLS-после-WSS handshake.
    
    **JID** (Jabber ID) — формат идентификатора в WhatsApp: `<phone>@s.whatsapp.net` для одиночных чатов, `<group_id>@g.us` для групп, `<lid>@lid` для новых identity-ID.
    
    **Pre-key** — заранее подготовленный публичный Curve25519-ключ, выкладываемый сервером. Получатель оффлайн? Не беда: у сервера лежит pre-key, инициатор делает X3DH с ним. Это и есть «асинхронный handshake», ключевая фича Signal.
    
    **Pairing** — процесс первичной авторизации устройства. Два варианта: QR-код (старый) и phone-code (новый, наш).

## Часть А. Что такое WhatsApp Web и почему так

### А.1. Кратко об истории

В 2015 Meta (тогда Facebook) выпустила WhatsApp Web — клиент в браузере, требующий парного телефона. До 2021 это работало как «зеркало»: телефон поддерживал коннект, web-клиент через него ходил. Если телефон офлайн — web не работал.

В 2021 появился **Multi-Device** — телефон стал просто одним из устройств, а сообщения шифруются для каждого устройства отдельно. Web/Desktop клиенты стали «полноценными» — могут работать без телефона.

Baileys эмулирует именно multi-device-клиента. По сути, это «фейковый WhatsApp Web», который представляется серверам Meta как браузерная сессия.

### А.2. Реверс-инжиниринг

Meta не публикует протокол. Что мы знаем — взято из:

- разбора JavaScript-кода WhatsApp Web в браузере;
- анализа WebSocket-фреймов через Wireshark/Frida;
- общественной работы предыдущих проектов: WhatsApp-Web-Reveng (2015), yowsup (2014), и [@adiwajshing/Baileys](https://github.com/adiwajshing/Baileys) (старый репозиторий, теперь форк продолжает [WhiskeySockets](https://github.com/WhiskeySockets/Baileys)).

Структура самого Baileys:

```
src/
├── Socket/         — WSS-клиент, обёртка над `ws`
├── Signal/         — Signal Protocol реализация (Curve25519, AES-GCM, HMAC-SHA256)
├── Binary/         — кодек "node"-структур протокола (encode/decode)
├── Defaults/       — константы: версия клиента, useragent, таймауты
├── Types/          — TypeScript-типы
├── Utils/          — медиа, encryption helpers, баффер-операции
└── WAUSync/        — синхронизация состояний
```

## Часть Б. Подключение

### Б.1. Полная цепочка

Когда наш `shermos-wa-client` стартует и зовёт `makeWASocket(...)` (см. [whatsapp-bridge/src/lib/baileys-client.ts](../../../whatsapp-bridge/src/lib/baileys-client.ts)), под капотом происходит:

```mermaid
sequenceDiagram
    participant N as Node.js (Baileys)
    participant DNS as DNS resolver
    participant W as Meta WSS edge
    participant K as auth-state (Redis)
    
    N->>DNS: resolve g.whatsapp.net
    DNS-->>N: IP (CDN edge)
    N->>W: TCP connect :443
    N->>W: TLS ClientHello
    W-->>N: TLS handshake done
    N->>W: HTTP/1.1 GET / (Upgrade: websocket, Sec-WebSocket-Protocol: chat)
    W-->>N: 101 Switching Protocols
    N->>W: Noise XX init (e)
    W-->>N: Noise XX response (e, ee, s, es)
    N->>W: Noise XX final (s, se)
    Note over N,W: Noise transport keys established
    N->>K: read creds from Redis
    K-->>N: {noiseKey, identityKey, registrationId, ...}
    N->>W: ClientHelloEnv (signed by identityKey)
    W-->>N: HandshakeMessage (server identity, devices)
    Note over N,W: now logged-in, encrypted channel running
```

По шагам:

1. **DNS lookup `g.whatsapp.net`** (или `web.whatsapp.com` — зависит от endpoint в `Defaults/`).
2. **TCP connect** на порт 443.
3. **TLS handshake.** Стандартный TLS 1.2/1.3. На этом уровне канал уже шифрован.
4. **WebSocket Upgrade.** HTTP/1.1 запрос с `Upgrade: websocket`, `Sec-WebSocket-Protocol: chat`. Сервер отвечает `101 Switching Protocols`. Дальше — бинарные WS-фреймы.
5. **Noise Protocol Handshake.** Внутри WS-канала ещё один handshake — Noise pattern `XX_25519_AESGCM_SHA256`:
   - `XX` — pattern с двумя static keys и трёмя сообщениями.
   - `25519` — Curve25519 для DH.
   - `AESGCM` — AES-256-GCM для шифрования transport-сообщений.
   - `SHA256` — для HKDF.
   После handshake'а у нас два transport-ключа (вход/выход), и каждый последующий WS-фрейм шифруется ими.
6. **Аутентификация.** Из Redis читается `creds.json` — наш сохранённый identity. Внутри: `noiseKey`, `identityKey` (Curve25519 пара), `registrationId` (uint32), `signedPreKey` и список «devices» (multi-device JID-ов), на которых мы парны. Шлём `ClientHelloEnv`, сервер отвечает деталями нашей сессии.

После этого канал готов: можно слать `iq`, получать `messages.upsert`, и т. д.

### Б.2. Почему так сложно

Каждый layer защищает что-то своё:

- **TLS** — защита от MITM на уровне TCP. Без него — любая прокси видела бы наш WS трафик в открытом виде.
- **Noise** — защита от MITM **самой Meta-инфраструктуры** между edge-серверами и application-серверами. То есть даже если кто-то внутри Meta получит дамп трафика на уровне TLS-termination, он не увидит содержимого Noise-payload.
- **Signal Protocol поверх Noise** — End-to-End шифрование между **устройствами**: даже Meta-серверы не могут расшифровать наши сообщения. Они хранят зашифрованный «mailbox» и роутят сообщения, но не читают.

Это много слоёв, и Baileys реализует их все.

## Часть В. Signal Double Ratchet

Подробное описание — в спеке [Double Ratchet Algorithm](https://signal.org/docs/specifications/doubleratchet/). Здесь — краткая интуиция.

### В.1. X3DH (handshake)

Когда Алиса хочет послать первое сообщение Бобу, она запрашивает с сервера комплект ключей Боба: `(IK_B, SPK_B, OPK_B)` — Identity Key, Signed Pre-Key, One-time Pre-Key. Делает четыре DH:

```
DH1 = DH(IK_A, SPK_B)
DH2 = DH(EK_A, IK_B)
DH3 = DH(EK_A, SPK_B)
DH4 = DH(EK_A, OPK_B)
```

`SK = HKDF(DH1 || DH2 || DH3 || DH4)` — общий секрет, из которого выводятся первые ratchet-ключи. Шифрует первое сообщение AES-GCM. Прелесть: **Боб мог быть оффлайн** — pre-key'и лежали на сервере заранее.

### В.2. Double Ratchet

После handshake'а у обеих сторон — два «храповика»:

- **Symmetric ratchet** (chain key) — на каждом сообщении сдвигается через HKDF, выдавая новый message-key. Одноразовый ключ для каждого сообщения.
- **DH ratchet** — когда ответная сторона отвечает, она генерирует новую DH-пару и кладёт публичный ключ в header сообщения. Получатель применяет `DH(my_priv, peer_pub)` → новый root key → пересоздаёт chain'ы.

Свойства:

- **Forward secrecy** — старые ключи не могут расшифровать новые сообщения (chain key обновляется).
- **Post-compromise security** — даже если у вас украли state, после нескольких DH-ratchet'ов ключи восстановятся.

В Baileys это реализовано в `src/Signal/`.

## Часть Г. Бинарный протокол WhatsApp

### Г.1. Формат фрейма

Каждый WebSocket-фрейм после Noise-decryption — это **сериализованный node**. Формат (упрощённо):

```
[1-byte tag/flags]
  [2-byte size]
[payload — сжатый zlib-flate, потом распакованный байткод]
```

Внутри payload — древовидная структура: «node» с атрибутами и вложенными node'ами. Псевдо-XML-подобная, но в бинарном кодировании со словарём («tokens») для сокращения частых строк.

Например, входящее сообщение в виде node:

```
<message from="996555111222@s.whatsapp.net"
         id="ABCDEF1234"
         t="1714900000"
         type="text">
  <enc v="2" type="msg" mediatype="..." count="1">
    [encrypted Signal-protocol payload]
  </enc>
</message>
```

Кодировщик: [Baileys/src/Binary/](https://github.com/WhiskeySockets/Baileys/tree/master/src/Binary). Там же словарь токенов и логика variable-length integer (varint).

### Г.2. Decryption pipeline

Когда WS-фрейм приходит:

1. Noise transport — расшифровать.
2. Binary decode — получить tree of nodes.
3. Найти node `<message>` или `<receipt>` или `<iq>` или `<presence>` …
4. Если `<message>` — внутри `<enc>` лежит Signal-зашифрованный payload. Достать `chain key` для этого peer'а из Redis (это «session»), сделать ratchet step, расшифровать.
5. Расшифрованный payload — это [proto-определение WAWebProtobufsE2E.proto](https://github.com/WhiskeySockets/Baileys/blob/master/proto/WAWebProtobufsE2E.proto). Десериализовать в JS-объект: `{ messageStubType, conversation, imageMessage, … }`.
6. Эмиттнуть событие `messages.upsert`.

Наш `whatsapp-bridge/src/lib/baileys-client.ts` подписан на это событие и шлёт нормализованный JSON в FastAPI POST `/internal/whatsapp/inbound`.

## Часть Д. Auth-state в Redis

`useRedisAuthState` (см. [whatsapp-bridge/src/lib/auth-state-redis.ts](../../../whatsapp-bridge/src/lib/auth-state-redis.ts)) хранит всё состояние Baileys в Redis под префиксом, заданным переменной окружения:

```typescript
const writeData = async (data: any, key: string) => {
  await redis.set(prefix + key, JSON.stringify(data, BufferJSON.replacer));
};
```

`BufferJSON` — спец-сериализатор Baileys, корректно кодирующий `Buffer` (бинарные ключи) в base64 и обратно.

Ключи:

- **`<prefix>creds`** — главный credentials-объект. Внутри:
  - `noiseKey` — для Noise transport handshake.
  - `signedIdentityKey` — наш main identity (Curve25519 keypair).
  - `signedPreKey` — подписанный pre-key.
  - `registrationId` — наш numerical ID, выданный серверами Meta.
  - `me` — наш JID (e.g. `123456789@s.whatsapp.net`).
  - `account` — серверный объект с подписью identity.
  - `myAppStateKeyId`, `nextPreKeyId`, `firstUnuploadedPreKeyId` — счётчики.
- **`<prefix>keys:pre-key-N`** — конкретный pre-key (Curve25519 пара), N — это id.
- **`<prefix>keys:session-<jid>`** — Signal-сессия с конкретным peer'ом. Внутри — cipher state, root key, current chain keys.
- **`<prefix>keys:sender-key-<groupJid>`** — для group-сообщений (в группах используется Sender Key Distribution Message + симметричный sender key).
- **`<prefix>keys:app-state-sync-key-<id>`** — ключи для шифрования app-state (синхронизация контактов и т.п.).

В нашем `.env` префикс выглядит как `baileys:auth:`, и команды на проде:

```bash
redis-cli --scan --pattern 'baileys:auth:*' | head
redis-cli memory usage 'baileys:auth:creds'
```

🔬 **Если удалить `baileys:auth:creds`** — следующий запуск bridge поднимется как «новое устройство», запросит pairing (QR или phone-code), и пока вы не пройдёте процесс на телефоне, никакие сообщения не пройдут.

🔬 **Если удалить `baileys:auth:keys:session-<jid>`** — поломается переписка с одним конкретным контактом, до тех пор, пока он не перешлёт SenderKey/Pre-key для пересборки сессии.

## Часть Е. Pairing

### Е.1. QR-код (старый способ)

При первом запуске Baileys генерирует pairing-payload:

```
ref || noisePub || identityPub || advancedSecret
```

Кодирует в base64 и рисует в QR-код. Пользователь сканирует с телефона (WhatsApp → Linked Devices). Телефон, увидев QR, шлёт серверам Meta «вот мой confirmation» — и теперь Baileys-клиент авторизован.

QR-код **обновляется каждые 30 секунд** — если медленно сканируете, Baileys пересоздаёт `ref` (один из элементов).

### Е.2. Phone-code (наш способ)

Появился в 2023. Вместо QR — Baileys генерирует **8-значный код**, отображает его, пользователь идёт в WhatsApp на телефоне → Linked Devices → Link a device → Link with phone number → вводит код. Сервер Meta сверяет — авторизация прошла.

Преимущество: можно настраивать удалённо без камеры. Недостаток: пользователь должен вручную вводить код на телефоне.

В нашем коде это делает [whatsapp-bridge/src/routes/pair.ts](../../../whatsapp-bridge/src/routes/pair.ts) — POST `/pair?phone=996555111222` возвращает `{ code: "ABCD-EFGH" }`.

## Часть Ж. В нашем коде

| Что | Где | Что делает |
|-----|-----|-----------|
| Создание сокета | [whatsapp-bridge/src/lib/baileys-client.ts](../../../whatsapp-bridge/src/lib/baileys-client.ts) | `makeWASocket({ version, auth, browser, printQRInTerminal })` |
| Auth state | [whatsapp-bridge/src/lib/auth-state-redis.ts](../../../whatsapp-bridge/src/lib/auth-state-redis.ts) | read/write/del в Redis |
| Express server | [whatsapp-bridge/src/index.ts](../../../whatsapp-bridge/src/index.ts) | listening на 127.0.0.1:3001 (client) или :3002 (manager) |
| `/send` endpoint | [whatsapp-bridge/src/routes/send.ts](../../../whatsapp-bridge/src/routes/send.ts) | POST `{to, text, interactive?, media?}` → `sock.sendMessage(...)` |
| `/pair` endpoint | [whatsapp-bridge/src/routes/pair.ts](../../../whatsapp-bridge/src/routes/pair.ts) | вызывает `sock.requestPairingCode(phone)` |
| `/status`, `/healthz` | [whatsapp-bridge/src/routes/status.ts](../../../whatsapp-bridge/src/routes/status.ts), index.ts | проверка `sock.ws.isOpen` и т.п. |
| Connect к нашему API | внутри baileys-client.ts | POST `${INGRESS_URL}` (= `http://localhost:9443/internal/whatsapp/inbound`) с заголовком `X-Bridge-Secret` |

При входящем сообщении (после расшифровки) bridge формирует payload:

```json
{
  "external_id": "ABCDEF1234",
  "phone_e164": "996555111222",
  "external_chat_id": "996555111222@s.whatsapp.net",
  "text": "Привет",
  "msg_type": "text",
  "bridge_role": "client",
  "raw": { "key": { "remoteJid": "...", "fromMe": false, "id": "..." }, ... }
}
```

И POST'ит на API. API — см. [src/api/routes_whatsapp.py](../../../src/api/routes_whatsapp.py) — проверяет HMAC, дёргает [src/bot/whatsapp_ingress.py](../../../src/bot/whatsapp_ingress.py) для нормализации.

## Что попробовать

!!! example "Команды на проде"
    ```bash
    # 1) Логи bridge
    journalctl -u shermos-wa-client -f -o short-iso
    journalctl -u shermos-wa-manager -f -o short-iso
    
    # 2) Состояние Baileys-сессии в Redis
    redis-cli --scan --pattern 'baileys:auth:*' | head -20
    
    # 3) Размер хранимого creds.json
    redis-cli memory usage 'baileys:auth:creds'
    
    # 4) Сколько pre-key'ев у нас живёт
    redis-cli --scan --pattern 'baileys:auth:keys:pre-key-*' | wc -l
    
    # 5) Сколько активных сессий
    redis-cli --scan --pattern 'baileys:auth:keys:session-*' | wc -l
    
    # 6) Healthcheck bridge'а
    curl -s http://127.0.0.1:3001/healthz | jq .
    curl -s http://127.0.0.1:3002/healthz | jq .
    
    # 7) Запросить pairing-код для нового номера (только если bridge не подключен)
    curl -X POST 'http://127.0.0.1:3001/pair' -H "X-Bridge-Secret: $BRIDGE_SHARED_SECRET" \
         -H "Content-Type: application/json" -d '{"phone":"996555111222"}'
    
    # 8) tcpdump WSS на исходящий
    sudo tcpdump -i ens5 -n -c 20 'host g.whatsapp.net or host web.whatsapp.com'
    ```

## Контрольные вопросы

1. Почему Baileys использует Signal Protocol поверх Noise поверх TLS? Что защищает каждый слой?
2. Что произойдёт, если удалить из Redis ключ `baileys:auth:creds`?
3. Чем bridge-сессия отличается от обычной WhatsApp Web в браузере? (Подсказка: User-Agent.)
4. Почему pre-key'и — публичные, и почему их можно безопасно класть на серверы Meta заранее?
5. Что произойдёт, если двое разных Baileys-процессов попытаются подключиться с одним `creds.json`?

## Дальше

[Bridge ↔ FastAPI: HTTP по loopback](bridge-to-api.md).
