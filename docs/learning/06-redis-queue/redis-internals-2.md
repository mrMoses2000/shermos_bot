# Redis #2: list/quicklist, LPUSH/BLMOVE/LREM в исходниках

## Что мы изучаем

В прошлой главе мы посмотрели Redis как сервер. Теперь — как реализованы **те самые команды**, которые мы используем для очереди:

- `LPUSH` — кладёт элемент в начало списка;
- `BRPOP` — атомарно забирает элемент с правого конца, блокируясь, если пусто;
- `BLMOVE` — атомарно забирает с одного списка и кладёт в другой, блокируясь;
- `LREM` — удаляет элемент по значению.

Все они работают над типом `list`. И сам этот тип — нетривиален: внутри это **quicklist**, гибрид связного списка и упакованных массивов.

## Часть А. Тип list — quicklist

В классическом Redis (до 3.2) были два представления для списков: ziplist (компактная упаковка для маленьких) и linkedlist (для больших). С версии 3.2 их заменили на **quicklist** — это связный список **узлов**, в каждом из которых лежит ziplist (упакованный массив).

### А.1. Структура

```c
/* [src/quicklist.h](https://github.com/redis/redis/blob/unstable/src/quicklist.h) */
typedef struct quicklist {
    quicklistNode *head;
    quicklistNode *tail;
    unsigned long count;     /* total entries в всех ziplist'ах */
    unsigned long len;       /* количество quicklistNode */
    int fill : QL_FILL_BITS; /* лимит на размер ziplist в узле */
    unsigned int compress : QL_COMP_BITS; /* compress middle nodes? */
    ...
} quicklist;

typedef struct quicklistNode {
    struct quicklistNode *prev;
    struct quicklistNode *next;
    unsigned char *zl;       /* указатель на ziplist (или lzf-сжатый) */
    unsigned int sz;         /* размер ziplist в байтах */
    unsigned int count : 16; /* сколько элементов в этом узле */
    unsigned int encoding : 2; /* 1=ziplist, 2=lzf */
    ...
} quicklistNode;
```

### А.2. Ziplist (внутри узла)

ziplist — это просто **один большой бинарный блок памяти**, в котором лежат записи подряд:

```
[zlbytes][zltail][zllen]  [entry1][entry2]...[entryN]  [zlend=0xFF]
   4B       4B     2B
```

Каждая `entry`:

```
[prev_entry_length][encoding][data]
```

`prev_entry_length` — длина предыдущей записи в байтах (для обратного хода). `encoding` — тип данных (короткое целое, длинное целое, длинный бинарь и т. д.).

**Зачем это:** компактность. Если у нас 1000 элементов по 50 байт — это 50 KB в одном плотном куске памяти, без оверхеда указателей и аллокаций. Очень cache-friendly.

**Минус:** O(N) на любую операцию в середине (включая insert и delete).

### А.3. Почему quicklist

Quicklist — компромисс:

- большой список разбивается на узлы (по умолчанию ≤ 128 элементов или ≤ 8 KB на узел);
- внутри узла — ziplist (компактно);
- между узлами — указатели (быстрый split/merge).

Push в `head` или `tail` — O(1) (новый узел, или extend ziplist в head/tail). Удаление по индексу — найти узел (linear по узлам) + linear внутри ziplist.

Для нашей очереди это идеально: мы только LPUSH в head и pop с tail. Оба — O(1) почти всегда.

## Часть Б. LPUSH

### Б.1. Реализация

`lpushCommand` ([src/t_list.c](https://github.com/redis/redis/blob/unstable/src/t_list.c)):

```c
void lpushCommand(client *c) {
    pushGenericCommand(c, LIST_HEAD, 0);
}

void pushGenericCommand(client *c, int where, int xx) {
    int j;
    robj *lobj = lookupKeyWrite(c->db, c->argv[1]);
    if (checkType(c, lobj, OBJ_LIST)) return;
    if (!lobj) {
        if (xx) { /* LPUSHX/RPUSHX requires existence */
            addReply(c, shared.czero);
            return;
        }
        lobj = createQuicklistObject();
        quicklistSetOptions(lobj->ptr, server.list_max_listpack_size, server.list_compress_depth);
        dbAdd(c->db, c->argv[1], lobj);
    }

    for (j = 2; j < c->argc; j++) {
        listTypePush(lobj, c->argv[j], where);
        server.dirty++;
    }

    addReplyLongLong(c, listTypeLength(lobj));
    
    char *event = (where == LIST_HEAD) ? "lpush" : "rpush";
    signalModifiedKey(c, c->db, c->argv[1]);
    notifyKeyspaceEvent(NOTIFY_LIST, event, c->argv[1], c->db->id);
    
    /* ВАЖНО для нашей темы: разбудить ждущих на BRPOP/BLMOVE */
    handleClientsBlockedOnKeys();
}
```

Что важно:

1. Если списка нет — создаётся. Это объясняет, почему нам не нужен `CREATE QUEUE` — `LPUSH` сам создаёт.
2. `listTypePush` модифицирует quicklist.
3. `handleClientsBlockedOnKeys` (через signalKeyAsReady) — **будит клиентов, которые висят на `BRPOP`/`BLMOVE`/`BLPOP` этого ключа**. Это критично для нашей очереди.

### Б.2. signalKeyAsReady и handleClientsBlockedOnKeys

[src/blocked.c](https://github.com/redis/redis/blob/unstable/src/blocked.c). Когда клиент делает `BRPOP queue:incoming 5` и список пуст, Redis **не отвечает сразу**. Вместо этого:

1. Кладёт клиента в hashtable `db->blocking_keys[key] → list of clients` и в timeout-heap.
2. Возвращает в event loop, обслуживает других.
3. Когда `LPUSH` модифицирует этот ключ, зовётся `signalKeyAsReady(db, key, type)`, которая помещает ключ в `server.ready_keys`.
4. В `beforeSleep` (помните `aeProcessEvents`?) Redis смотрит ready_keys и обрабатывает заблокированных клиентов.
5. Кому-то (по FIFO порядку среди заблокированных) даёт элемент списка.

🔬 **Это и есть суть атомарности:** между моментом, когда LPUSH модифицировал список, и моментом, когда заблокированный клиент получил элемент, **никаких других команд не выполнилось**. Это гарантия одного потока Redis.

## Часть В. BRPOP

`brpopCommand` ([src/t_list.c](https://github.com/redis/redis/blob/unstable/src/t_list.c)):

```c
void brpopCommand(client *c) {
    blockingPopGenericCommand(c, LIST_TAIL);
}

void blockingPopGenericCommand(client *c, int where) {
    /* Парсим timeout (последний аргумент) */
    if (getTimeoutFromObjectOrReply(c, c->argv[c->argc-1], &timeout, UNIT_SECONDS) != C_OK) return;

    for (j = 1; j < c->argc-1; j++) {
        o = lookupKeyWrite(c->db, c->argv[j]);
        if (o && checkType(c, o, OBJ_LIST)) return;
        if (o != NULL && listTypeLength(o) != 0) {
            /* Есть элемент — берём сразу */
            value = listTypePop(o, where);
            addReplyArrayLen(c, 2);
            addReplyBulk(c, c->argv[j]);
            addReplyBulk(c, value);
            return;
        }
    }

    /* Все ключи пусты — блокируемся */
    blockForKeys(c, BLOCKED_LIST, c->argv+1, c->argc-2, timeout, NULL, NULL, NULL);
}
```

**`blockForKeys`** — суть:

```c
void blockForKeys(client *c, int btype, robj **keys, int numkeys, ...) {
    c->bstate.btype = btype;
    /* ... */
    for (j = 0; j < numkeys; j++) {
        de = dictAddOrFind(c->db->blocking_keys, keys[j]);
        l = dictGetVal(de);
        if (l == NULL) { l = listCreate(); dictSetVal(c->db->blocking_keys, de, l); }
        listAddNodeTail(l, c);  /* добавляем себя в список ожидающих */
    }
    blockClient(c, btype);
}
```

`blockClient` помечает клиента как блокированного, отключает чтение его сокета, и Redis перестаёт обрабатывать его команды до пробуждения.

### Таймаут

При `BRPOP key timeout`, если до timeout никто не ответил, Redis сам разбудит клиента и вернёт `nil`. Реализовано через time event в `ae.c`, который раз в N мс пробегает heap и снимает истёкших.

## Часть Г. BLMOVE — наша рабочая лошадка

`BLMOVE source destination LEFT|RIGHT LEFT|RIGHT timeout` — атомарно: «возьми с одного конца source, положи на конец destination, заблокируйся, если source пуст».

В нашей очереди — `BLMOVE queue:incoming queue:processing:client RIGHT LEFT 5`:

- забираем с правого конца `queue:incoming` (FIFO: туда LPUSH'или, отсюда забираем — самый старый);
- кладём на левый конец `queue:processing:client`;
- ждём до 5 секунд, если пусто.

### Г.1. Реализация

`blmoveCommand` ([src/t_list.c](https://github.com/redis/redis/blob/unstable/src/t_list.c)):

```c
void blmoveCommand(client *c) {
    int wherefrom, whereto;
    mstime_t timeout;

    if (getListPositionFromObjectOrReply(c, c->argv[3], &wherefrom) != C_OK) return;
    if (getListPositionFromObjectOrReply(c, c->argv[4], &whereto) != C_OK) return;
    if (getTimeoutFromObjectOrReply(c, c->argv[5], &timeout, UNIT_SECONDS) != C_OK) return;

    lmoveGenericCommand(c, wherefrom, whereto, timeout);
}

void lmoveGenericCommand(client *c, int wherefrom, int whereto, mstime_t timeout) {
    robj *sobj = lookupKeyWrite(c->db, c->argv[1]);
    if (sobj == NULL || listTypeLength(sobj) == 0) {
        /* пусто — может быть, блокируемся */
        if (timeout > 0 && !(c->flags & CLIENT_DENY_BLOCKING)) {
            blockForKeys(c, BLOCKED_LIST, &c->argv[1], 1, timeout, ...);
            return;
        }
        addReplyNull(c);
        return;
    }
    /* Есть данные — выполняем сразу */
    robj *value = listTypePop(sobj, wherefrom);
    robj *dobj = lookupKeyWrite(c->db, c->argv[2]);
    if (dobj == NULL) {
        dobj = createQuicklistObject();
        dbAdd(c->db, c->argv[2], dobj);
    }
    listTypePush(dobj, value, whereto);

    addReplyBulk(c, value);
    decrRefCount(value);
    
    /* Уведомляем тех, кто блокируется на dobj */
    signalKeyAsReady(c->db, c->argv[2], OBJ_LIST);
    server.dirty += 2;
}
```

### Г.2. Почему BLMOVE атомарен

Потому что между `listTypePop(sobj)` и `listTypePush(dobj)` **ничего другого не выполняется** в Redis (однопоточность). Полные исходники команды — в [src/t_list.c](https://github.com/redis/redis/blob/unstable/src/t_list.c). Это два последовательных шага в одной команде. Если бы в этот момент что-то сломалось (Redis crashed) — мы остались бы без элемента в обоих списках. Это маловероятно, но возможно. Защита — `recover_stuck_jobs` на нашей стороне ([глава our-queue](our-queue.md)).

🧪 **Glimpse в lmoveGenericCommand:** в реальном коде есть ещё пути для блокировки на destination ключе (если тот тоже пуст и нам надо ждать), уведомления keyspace events, и работа с CLIENT_REPRL — но суть не меняется.

## Часть Д. LREM

`LREM key count value`:
- `count > 0` — удалить от head не более `count` совпадений с value;
- `count < 0` — удалить от tail;
- `count == 0` — удалить все.

Мы используем `LREM processing 1 payload` для acknowledge: «забери ровно один элемент равный нашему payload'у с начала».

```c
void lremCommand(client *c) {
    long toremove, removed = 0;
    if (getLongFromObjectOrReply(c, c->argv[2], &toremove, NULL) != C_OK) return;

    listTypeIterator *li = listTypeInitIterator(subject, fromtail ? -1 : 0, fromtail ? LIST_HEAD : LIST_TAIL);
    listTypeEntry entry;
    while (listTypeNext(li, &entry)) {
        if (listTypeEqual(&entry, c->argv[3])) {
            listTypeDelete(li, &entry);
            removed++;
            if (toremove && removed == toremove) break;
        }
    }
    listTypeReleaseIterator(li);
    addReplyLongLong(c, removed);
}
```

Это **O(N)** в худшем случае. Если processing-список разрастётся до тысяч элементов, ack может стать заметно медленным. У нас на проде он почти всегда ≤ 5 (обработка идёт быстро), так что не страшно — но знать стоит.

🔬 **Сравнение по сложности:**

| Операция | Сложность |
|----------|-----------|
| `LPUSH` | O(1) amortized |
| `RPOP` | O(1) |
| `BRPOP` | O(1) для забора, O(1) для блокировки |
| `BLMOVE` | O(1) если source не пуст |
| `LREM count value` | O(N) — линейный поиск |
| `LRANGE 0 -1` | O(N) |
| `LLEN` | O(1) |

## Часть Е. Что именно мы делаем в нашей очереди

Кратко (детально — в [«Наша очередь»](our-queue.md)):

```
producer (api):
    LPUSH queue:incoming <job_json>      # O(1)

consumer (worker):
    BLMOVE queue:incoming queue:processing:client RIGHT LEFT 5
    # → забрали из incoming + положили в processing атомарно
    
    [process job ...]
    
    LREM queue:processing:client 1 <job_json>     # ack
    # → удалить элемент из processing (~O(длины processing))
```

Если воркер падает между BLMOVE и LREM — задача остаётся в `queue:processing:client`. Restart'нувшийся воркер делает `recover_stuck_jobs` и переносит обратно.

## В нашем проекте

| Команда Redis | Где зовём |
|---------------|-----------|
| `LPUSH` | `src/db/redis_client.py:enqueue_job` |
| `BRPOP` (legacy fallback) | `src/db/redis_client.py:dequeue_job` |
| `BLMOVE` | `src/db/redis_client.py:dequeue_job_safe` |
| `LREM` | `src/db/redis_client.py:ack_job` |
| `LRANGE`/`LLEN` | в `recover_stuck_jobs` (`src/queue/worker.py:726`) |

## Что попробовать

```bash
# Размер очереди прямо сейчас
redis-cli LLEN queue:incoming
redis-cli LLEN queue:processing:client

# Подсмотреть, что лежит в processing (без модификации)
redis-cli LRANGE queue:processing:client 0 -1 | head -3

# Посмотреть в реальном времени, кто что делает
redis-cli MONITOR | grep -E 'LPUSH|BLMOVE|LREM'
```

## Контрольные вопросы

1. Почему quicklist быстрее обычного связного списка для FIFO-операций?
2. Что произойдёт, если 10 воркеров одновременно сделают `BLMOVE` на пустой `queue:incoming`, и в этот момент придёт один `LPUSH`?
3. Зачем нам отдельный `queue:processing:client`, если `BLMOVE` уже сам по себе атомарный?
4. Сколько времени занимает `LREM` на списке из 1000 элементов?
5. Может ли элемент быть «в обеих очередях» (incoming и processing) в один момент времени?

## Дальше

[Наша очередь: enqueue → BLMOVE → ack → recovery](our-queue.md).
