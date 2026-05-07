# Путь TCP-пакета через ядро Linux

## Что мы изучаем и зачем

В этой главе мы провожаем **один TCP-пакет** от момента, когда он прилетает на сетевую карту нашей EC2-машины, до момента, когда `epoll_wait` в `uvicorn` (FastAPI) просыпается и говорит: «есть данные на этом сокете». А потом — обратно: как ответ из user-space идёт в провод и улетает наружу.

Привязка к проекту: это **шаги 2 и 8** красной нити. Когда WhatsApp-сервер шлёт `shermos-wa-client`'у новое сообщение, или когда worker через `requests` шлёт POST в bridge — каждый раз, тысячи раз в день, ядро делает то, что описано ниже. Без понимания этого вы не сможете сказать, почему `top` показывает 30% `%si` (softirq) или зачем в `ss -tnp` появляются сокеты в состоянии `CLOSE-WAIT`.

Глава длинная. Если торопитесь — читайте только Базовый слой (без 🔬 и 🧪).

## Декорации: где мы

Наша система — Ubuntu 24.04 на EC2 `t3.medium` (2 vCPU, 4 GB RAM), virtio-net в качестве сетевой карты. Ядро — `6.8.0-aws` или близкое (зависит от текущего обновления). Виртуальный интерфейс наружу называется `ens5`. Loopback — стандартный `lo`. Docker создаёт `docker0` (bridge) и пары `vethXXX` для контейнеров.

Адрес EC2 — внутренний `172.31.x.x`, наружный (Elastic IP) — публичный. Между ними — NAT на гипервизоре AWS, нас не касается; ядро видит только внутренний.

## Часть А. Приём пакета

```mermaid
flowchart TB
    NIC["NIC<br/>(virtio-net)"] -->|hardware IRQ| IRQH["irq handler<br/>(napi_schedule)"]
    IRQH -->|softirq raised| KSI["ksoftirqd / softirq context"]
    KSI -->|napi_poll| DRV["драйвер virtio_net<br/>читает ring buffer"]
    DRV -->|alloc sk_buff| SKB[sk_buff]
    SKB -->|netif_receive_skb| IPS["IP-стек<br/>ip_rcv → ip_local_deliver"]
    IPS -->|tcp_v4_rcv| TCPS["TCP<br/>находит struct sock"]
    TCPS -->|tcp_data_queue| RQ["receive queue<br/>сокета"]
    TCPS -->|sock_def_readable| WAKE["разбудить ждущих<br/>через wait_queue"]
    WAKE -->|set_bit + wake_up| EPOLLR["ep_poll_callback<br/>помещает FD в ready list"]
    EPOLLR -->|wake_up| EPW["ждущий поток<br/>в epoll_wait"]
    EPW -->|return из syscall| US["user-space<br/>(uvicorn)"]
    US -->|read(fd, ...)| TCPS
```

### А.1. Сетевая карта (NIC) принимает Ethernet-фрейм

В EC2 у нас не настоящая железная карта, а **virtio-net** — паравиртуализированный интерфейс. Между нашим ядром и гипервизором (Nitro) есть кольцевые буферы: `vring rx` и `vring tx`. Гипервизор кладёт прибывшие пакеты в `vring rx`, мы их забираем; и наоборот.

Когда гипервизор положил пакет, он пингует наш ядро через **MSI-X interrupt** — это сигнал «есть работа». В ядре сразу выполняется **hardware IRQ handler**:

```c
/* drivers/net/virtio_net.c */
static irqreturn_t vi_interrupt(int irq, void *opaque)
{
    struct virtnet_info *vi = opaque;
    /* отключаем дальнейшие IRQ от этой очереди, чтобы не молотило */
    virtqueue_disable_cb(vi->rq->vq);
    /* планируем NAPI poll */
    napi_schedule(&vi->rq->napi);
    return IRQ_HANDLED;
}
```

Здесь критически важно: hardware IRQ-обработчик **не делает работу сам**. Он только говорит: «есть пакет, в softirq контексте надо забрать». Это нужно, чтобы IRQ-handler был быстрым (он работает с выключенными прерываниями на ядре).

!!! note "Определение"
    **NAPI** (New API) — механизм, при котором драйвер ставит в очередь задачу на чтение пачки пакетов разом, вместо того чтобы получать прерывание на каждый отдельный пакет. Введён в ядре ~2.4, стандартен с 2.6. Снижает накладные расходы при высокой нагрузке.

### А.2. softirq → napi_poll → драйвер забирает пакет

После hardware IRQ ядро сразу выполняет **softirq** того же CPU. Точнее — пытается; если timeslice IRQ-handler'а уже исчерпан, softirq делегируется в kernel thread `ksoftirqd/N` (где N — номер CPU).

`NET_RX_SOFTIRQ` обработчик (`net/core/dev.c:net_rx_action`):

```c
static __latent_entropy void net_rx_action(struct softirq_action *h)
{
    struct softnet_data *sd = this_cpu_ptr(&softnet_data);
    /* список NAPI-обработчиков, готовых к poll */
    LIST_HEAD(list);
    list_splice_init(&sd->poll_list, &list);

    while (!list_empty(&list)) {
        struct napi_struct *n = list_first_entry(&list, struct napi_struct, poll_list);
        budget -= napi_poll(n, &repoll);  /* зовём драйвер */
        ...
    }
}
```

`napi_poll` для virtio-net:

```c
/* drivers/net/virtio_net.c */
static int virtnet_poll(struct napi_struct *napi, int budget)
{
    /* пока есть пакеты в vring rx и budget не исчерпан */
    while (received < budget) {
        struct sk_buff *skb = receive_buf(vi->rq, ...);
        if (!skb) break;
        napi_gro_receive(napi, skb);  /* отдаём в стек */
        received++;
    }
    if (received < budget) {
        /* всё разобрали, можно снова разрешить IRQ */
        napi_complete_done(napi, received);
        virtqueue_enable_cb(vi->rq->vq);
    }
    return received;
}
```

Что здесь интересного:

- **budget** — лимит «сколько пакетов можно забрать за один заход softirq». Стандартно 64. Это чтобы один поток пакетов не съел весь CPU и другие softirq не загнулись.
- **GRO** (Generic Receive Offload) — оптимизация: если в кольце пришли подряд несколько TCP-сегментов одного потока, ядро их **склеивает** в один большой `sk_buff`. Это уменьшает работу выше по стеку. Можно отключить через `ethtool -K ens5 gro off` (в нашем проекте не делаем).

### А.3. Что такое sk_buff

!!! note "Определение"
    **sk_buff** (socket buffer, [include/linux/skbuff.h](https://github.com/torvalds/linux/blob/master/include/linux/skbuff.h)) — основная структура данных для одного «пакета» в ядре. Содержит:
    
    - указатели на области заголовков (`struct ethhdr *`, `struct iphdr *`, `struct tcphdr *`);
    - указатель на data (payload) и его длину;
    - метаданные: входящий интерфейс (`dev`), временна́я метка (`tstamp`), флаги (`pkt_type`), поле `cb[48]` для управляющих данных уровня выше;
    - указатели на следующий/предыдущий `sk_buff` в очереди (т. е. `sk_buff` — ещё и узел двусвязного списка).

Структура содержит порядка 200 полей. Размер — около 232 байт (без payload). Payload лежит в отдельной области, на которую sk_buff просто указывает; саму память выделяет slab-allocator из `skbuff_head_cache`.

🔬 **Глубже:** при выделении `sk_buff` ядро может использовать **page_frag** — резервированную страницу, из которой откусывается кусок. Это быстрее, чем `kmalloc`. В драйвере `virtio_net` — `napi_alloc_skb`. Если очень интересно — смотрите [net/core/skbuff.c:__alloc_skb](https://github.com/torvalds/linux/blob/master/net/core/skbuff.c).

### А.4. Через стек: Ethernet → IP → TCP

`napi_gro_receive` → `__netif_receive_skb_core` ([net/core/dev.c](https://github.com/torvalds/linux/blob/master/net/core/dev.c)) — функция, которая:

1. Проверяет, нет ли таких хитрых вещей, как VLAN, bonding, VXLAN.
2. Смотрит ethertype (для IPv4 — 0x0800).
3. Зовёт обработчик протокола: `ip_rcv` ([net/ipv4/ip_input.c](https://github.com/torvalds/linux/blob/master/net/ipv4/ip_input.c)).

`ip_rcv`:

1. Проверяет IP-чексум.
2. Проверяет, нам ли пакет (по `dst_addr`). Если не нам и forwarding выключен — drop.
3. Зовёт **netfilter PREROUTING hook** — здесь работают iptables-правила (включая Docker-NAT).
4. Делает routing decision: `ip_route_input_slow` решает, доставить пакет локально (`ip_local_deliver`) или отфорвардить (`ip_forward`).

Для нашего случая (входящий на наш IP) — `ip_local_deliver` → `ip_local_deliver_finish` → диспетчер по протоколу:

```c
/* net/ipv4/ip_input.c (упрощённо) */
static int ip_local_deliver_finish(struct net *net, struct sock *sk, struct sk_buff *skb)
{
    int protocol = ip_hdr(skb)->protocol;
    struct net_protocol *ipprot = inet_protos[protocol];
    return ipprot->handler(skb);  /* для TCP — tcp_v4_rcv */
}
```

### А.5. TCP-приём: tcp_v4_rcv

`tcp_v4_rcv` ([net/ipv4/tcp_ipv4.c](https://github.com/torvalds/linux/blob/master/net/ipv4/tcp_ipv4.c)) — это длинная функция, делающая четыре главных вещи:

1. **Найти сокет.** По четвёрке `(saddr, sport, daddr, dport)` и таблице хешей `tcp_hashinfo`. Это lookup в `inet_lookup` — двухуровневый: сначала ищем в `ehash` (established sockets, есть конкретное соединение), если нет — в `lhash` (listen sockets, для SYN-пакетов).

2. **Проверить TCP-checksum.** Если плохая — drop.

3. **Доставить в зависимости от состояния сокета:**
   - `TCP_LISTEN` → `tcp_v4_do_rcv` → `tcp_v4_hnd_req` (создание new connection from SYN) или `tcp_check_req` (продолжение handshake).
   - `TCP_ESTABLISHED` → `tcp_rcv_established` (быстрый путь для уже установленных соединений).
   - Прочее (SYN_SENT, FIN_WAIT, …) → `tcp_rcv_state_process` (медленный путь).

4. **Положить data в receive queue** — если в пакете есть payload и он уместен по sequence number, `tcp_data_queue` кладёт его в `sk->sk_receive_queue`. Если порядковый номер не следующий ожидаемый — пакет идёт в `sk->tcp_rtx_queue` или `out_of_order_queue` для последующей пересборки.

### А.6. Ключевой момент: `sock_def_readable`

После того как данные положены в очередь сокета, надо **разбудить ждущего читателя**. Это делает `sock_def_readable` ([net/core/sock.c](https://github.com/torvalds/linux/blob/master/net/core/sock.c)):

```c
static void sock_def_readable(struct sock *sk)
{
    struct socket_wq *wq;
    rcu_read_lock();
    wq = rcu_dereference(sk->sk_wq);
    if (skwq_has_sleeper(wq))
        wake_up_interruptible_sync_poll(&wq->wait, EPOLLIN | EPOLLPRI |
                                                EPOLLRDNORM | EPOLLRDBAND);
    sk_wake_async(sk, SOCK_WAKE_WAITD, POLL_IN);
    rcu_read_unlock();
}
```

`wake_up_interruptible_sync_poll` пробегает по списку **wait queue** этого сокета и зовёт callback'и. Один из таких callback'ов — `ep_poll_callback` (`fs/eventpoll.c`), он стоит там, потому что в нашем случае user-space зарегистрировал FD сокета в epoll-инстансе.

### А.7. epoll: как FD попадает в ready list

Когда uvicorn (или любой asyncio-процесс) регистрирует FD в epoll через:

```c
epoll_ctl(epfd, EPOLL_CTL_ADD, sockfd, &ev);
```

Внутри [fs/eventpoll.c](https://github.com/torvalds/linux/blob/master/fs/eventpoll.c):

```c
static int ep_insert(...)
{
    struct epitem *epi = kmem_cache_zalloc(...);
    /* регистрируем callback в wait queue файла */
    init_poll_funcptr(&epq.pt, ep_ptable_queue_proc);
    epi->ffd.file->f_op->poll(file, &epq.pt);
    ...
}

static void ep_ptable_queue_proc(struct file *file, wait_queue_head_t *whead, poll_table *pt)
{
    /* сюда передан wait_queue_head сокета (из sk->sk_wq) */
    init_waitqueue_func_entry(&pwq->wait, ep_poll_callback);
    add_wait_queue(whead, &pwq->wait);
}
```

То есть: **в `wait queue` сокета лежит callback, ведущий обратно в epoll**. Когда `sock_def_readable` будит wait queue, вызывается `ep_poll_callback`:

```c
static int ep_poll_callback(wait_queue_entry_t *wait, unsigned int mode, ...)
{
    struct epitem *epi = ep_item_from_wait(wait);
    struct eventpoll *ep = epi->ep;

    /* добавляем epi в ready list epoll */
    list_add_tail_lockless(&epi->rdllink, &ep->rdllist);

    /* будим ждущего в epoll_wait */
    if (waitqueue_active(&ep->wq))
        wake_up(&ep->wq);
    ...
}
```

Этот код выполняется всё ещё в softirq контексте (потому что мы пришли из `tcp_v4_rcv` → `sock_def_readable`). То есть пакет ещё не вышел из softirq, а мы уже разбудили user-process.

### А.8. user-space просыпается

В user-space был наш `uvicorn` (Python, asyncio). Он висел на `epoll_wait`:

```python
# selectors.EpollSelector
events = self._selector.poll(timeout)
```

Что под капотом — `epoll_wait(2)` syscall:

```c
SYSCALL_DEFINE4(epoll_wait, int, epfd, struct epoll_event __user *, events, int, maxevents, int, timeout)
{
    ...
    return do_epoll_wait(epfd, events, maxevents, &to);
}
```

Этот syscall до прихода данных был в состоянии **interruptible sleep**, висел в `wait_queue` epoll'а. Когда `ep_poll_callback` сделал `wake_up(&ep->wq)`, scheduler перевёл нашу task'у в runnable, на ближайшем context switch она запустилась, проверила `ep->rdllist`, скопировала готовые `epoll_event` в user-buffer и вернулась из syscall в Python.

Дальше Python в `selectors` понял, какой FD готов, ткнул в callback, asyncio передал управление в корутину, которая делает `await reader.read(...)`. Внутри — `recv(2)` syscall:

```c
SYSCALL_DEFINE6(recvfrom, ...)
{
    sock = sockfd_lookup(fd);
    err = sock_recvmsg(sock, &msg, flags);
    ...
}
```

`sock_recvmsg` → `tcp_recvmsg` (`net/ipv4/tcp.c`) — тот идёт в `sk->sk_receive_queue`, забирает байты из `sk_buff`, копирует в user-buffer через `skb_copy_datagram_msg`. После того как из `sk_buff` всё забрали — он освобождается (`__kfree_skb`).

Конец Части А. Пакет в user-space.

### Сколько это всего стоит

Один пакет от прихода на NIC до user-space — **~3–10 микросекунд** на современном x86 ядре. Доминируют:

- IRQ handling + softirq scheduling: ~1 μs
- IP/TCP processing: ~1–2 μs
- wake_up + context switch: ~2–5 μs (сильно зависит от состояния системы)

Это в идеальных условиях. На загруженной машине — десятки μs.

### Loopback fast path { #loopback-fast-path }

Если destination IP — `127.0.0.1`, то путь **сильно короче**. В нашем проекте это критично: bridge → API, worker → bridge, outbox → bridge — всё loopback.

В драйвере **lo** ([drivers/net/loopback.c:loopback_xmit](https://github.com/torvalds/linux/blob/master/drivers/net/loopback.c)):

```c
static netdev_tx_t loopback_xmit(struct sk_buff *skb, struct net_device *dev)
{
    /* skb приходит от sender (TX path), без NIC. */
    skb->protocol = eth_type_trans(skb, dev);
    /* напрямую в RX path */
    if (likely(netif_rx(skb) == NET_RX_SUCCESS)) ...
}
```

То есть skb из TX-пути одного сокета **сразу** попадает в RX-путь другого, минуя NIC, virtio, MSI, NAPI. Никаких драйверов, никаких прерываний. Только softirq на принимающей стороне (и то — очень дешёвый, потому что чексумы можно скипнуть: `skb->ip_summed = CHECKSUM_UNNECESSARY` ставит сам loopback).

Это объясняет, почему latency между bridge и API у нас ~50–200 μs (доминирует Python и FastAPI), а не миллисекунды как при настоящей сети.

🔬 **Ещё глубже:** для AF_UNIX сокетов loopback ещё быстрее — там вообще не строится IP-пакет, данные копируются из одного `sk_buff` в `sk_receive_queue` другого через `unix_dgram_sendmsg`. Но мы используем TCP-loopback (`127.0.0.1:9443`), потому что Node.js HTTP-клиент проще указать через URL.

## Часть Б. Отправка пакета

```mermaid
flowchart TB
    US["user-space<br/>(write/sendmsg)"] -->|syscall| TCPSND["tcp_sendmsg"]
    TCPSND -->|tcp_push| QDISC["qdisc<br/>(traffic shaping)"]
    QDISC -->|dev_queue_xmit| DRV2["драйвер NIC<br/>(virtio_net_xmit)"]
    DRV2 -->|записать в vring tx| VRING["vring tx"]
    VRING -->|notify hypervisor| GOOUT["пакет<br/>уходит в сеть"]
```

### Б.1. send/write

User-space сделал `send(fd, buf, len, 0)` или `write(fd, buf, len)`. Через VFS-таблицу `struct file_operations`, у сокетов это `sock_sendmsg` → для TCP `tcp_sendmsg` ([net/ipv4/tcp.c](https://github.com/torvalds/linux/blob/master/net/ipv4/tcp.c)).

`tcp_sendmsg` упрощённо:

1. Лочит сокет (`lock_sock`).
2. Пока есть данные в user-buffer и не превышено `sk->sk_sndbuf`:
   - выделяет/расширяет `sk_buff` для текущего сегмента;
   - копирует кусок payload из user-space (`copy_from_user`);
   - если можно (Nagle off, окно позволяет) — пушит сегмент в IP-стек.
3. Если буфер сокета переполнен — корутина блокируется на wait queue (или возвращает `EAGAIN` для non-blocking).

### Б.2. IP → qdisc → драйвер

`tcp_push` → `__tcp_transmit_skb` → `ip_queue_xmit` → `ip_finish_output2` → `dev_queue_xmit` → попадаем в **qdisc** интерфейса.

!!! note "Определение"
    **qdisc** (queueing discipline) — слой управления выходной очередью устройства. По умолчанию — `pfifo_fast` (приоритетная FIFO с тремя уровнями) или `fq_codel`/`fq` на современных дистрибутивах. Это место, где можно делать traffic shaping (`tc qdisc`).

`dev_hard_start_xmit` зовёт `ndo_start_xmit` драйвера, для virtio-net это `start_xmit`:

```c
static netdev_tx_t start_xmit(struct sk_buff *skb, struct net_device *dev)
{
    struct virtnet_info *vi = netdev_priv(dev);
    struct send_queue *sq = &vi->sq[0];

    err = xmit_skb(sq, skb);  /* пишет дескриптор в vring tx */
    virtqueue_kick(sq->vq);   /* нотифицирует гипервизор */
    return NETDEV_TX_OK;
}
```

Гипервизор просыпается, читает vring tx, отдаёт пакет дальше — в нашем случае на физическую NIC, а та — на следующий хоп AWS Network Load Balancer'а или прямо в роутер.

### Б.3. Что произошло с sk_buff

После `start_xmit` ядро формально передало владение `sk_buff` драйверу. Драйвер, получив подтверждение от гипервизора, вызывает `dev_kfree_skb_any` — память освобождается обратно в slab cache. (Оптимизация: TCP может сохранить `sk_buff` для возможного retransmit и освободить только после ACK.)

## Часть В. Что мы видим как user-space

Когда вы делаете на проде:

```
strace -p $(pgrep -f shermos-api) -e trace=epoll_wait,read,write,sendto,recvfrom 2>&1 | head -50
```

Вы увидите примерно:

```
epoll_wait(3, [{events=EPOLLIN, data={u32=8, u64=8}}], 64, 60000) = 1
recvfrom(8, "POST /internal/whatsapp/inbound HTTP/1.1\r\n...", 65536, 0, NULL, NULL) = 1234
... (обработка в Python)
sendto(8, "HTTP/1.1 200 OK\r\n...", 87, 0, NULL, 0) = 87
epoll_wait(3, ...)
```

Каждая такая строчка — это **миллионы инструкций ядра** под капотом. Понимая, что описано выше, вы можете оценить:

- сколько раз в `top -H` будет видно `ksoftirqd/N` под нагрузкой;
- почему `tcpdump -i lo` ловит и приходящие, и уходящие пакеты loopback;
- что значит «receive queue full» в `netstat -s | grep -i overflow`.

## В нашем проекте

Конкретные точки, где это работает прямо сейчас:

- `src/api/routes_whatsapp.py:25` — обработчик HTTP-запроса от bridge. Каждый его запуск — это `epoll_wait` → `recvfrom` → парсинг → `sendto`. На loopback fast path.
- `whatsapp-bridge/src/index.ts` — Express-сервер, та же история, только с другой стороны (он принимает от API + от Meta). С Meta — настоящий путь через NIC.
- `src/db/postgres.py:48-75` — пул `asyncpg`. Это TCP к Docker-bridged Postgres. Путь — через `docker0`, NAT, обратно. Подробно — в [главе Docker network](../03-services/docker-network.md).
- `src/db/redis_client.py:17-182` — то же, только Redis.

## Что попробовать (на проде)

!!! example "Посмотреть путь пакета своими глазами"
    ```bash
    # 1. Видим, что softirq нагружен сетью
    mpstat -P ALL 1 5
    # Колонка %soft показывает softirq. Если высокое — значит, ядро много молотит на сеть.
    
    # 2. Список зарегистрированных protocol handlers
    cat /proc/net/protocols
    
    # 3. Текущие TCP-сокеты с состоянием
    ss -tnp | head -20
    # Колонка State, и за каждым — Pid процесса.
    
    # 4. Трасса входящих пакетов на loopback
    sudo tcpdump -i lo -n -c 10 'port 9443'
    # увидите оба направления: с client-port → 9443 и обратно.
    
    # 5. Заглянуть в softirq статистику ядра
    cat /proc/softirqs | head -10
    # NET_RX и NET_TX — наши.
    ```

🧪 **Ещё:** на машине с `bpftrace` можно увидеть конкретные функции ядра, которые выполняются при приёме пакета:

```
sudo bpftrace -e 'kprobe:tcp_v4_rcv { @[comm, pid] = count(); }' 
```

(Запустится трасса; через 10 секунд Ctrl-C — и вы увидите, кто и сколько раз позвал tcp_v4_rcv.)

## Контрольные вопросы

1. Что такое `sk_buff` и почему он содержит указатели на собственные подуровни (eth/ip/tcp), а не сами заголовки?
2. Почему hardware IRQ-handler не делает работу сам, а планирует softirq?
3. Что произойдёт, если процесс не успевает читать из сокета быстрее, чем пакеты приходят?
4. Чем отличается путь TCP-пакета на `127.0.0.1` от пути «через провод»? Какие функции ядра пропускаются?
5. Как именно ядро будит процесс, спящий в `epoll_wait`? Что такое `ep_poll_callback`?

## Ссылки на исходники

- [drivers/net/virtio_net.c](https://github.com/torvalds/linux/blob/master/drivers/net/virtio_net.c) — наш драйвер NIC.
- [net/core/dev.c](https://github.com/torvalds/linux/blob/master/net/core/dev.c) — `netif_receive_skb`, `net_rx_action`, `dev_queue_xmit`.
- [net/ipv4/ip_input.c](https://github.com/torvalds/linux/blob/master/net/ipv4/ip_input.c) — `ip_rcv`, `ip_local_deliver`.
- [net/ipv4/tcp_ipv4.c](https://github.com/torvalds/linux/blob/master/net/ipv4/tcp_ipv4.c) — `tcp_v4_rcv`, `tcp_v4_do_rcv`.
- [net/ipv4/tcp.c](https://github.com/torvalds/linux/blob/master/net/ipv4/tcp.c) — `tcp_recvmsg`, `tcp_sendmsg`, `tcp_data_queue`.
- [net/core/sock.c](https://github.com/torvalds/linux/blob/master/net/core/sock.c) — `sock_def_readable`, `sock_init_data`.
- [fs/eventpoll.c](https://github.com/torvalds/linux/blob/master/fs/eventpoll.c) — `ep_poll_callback`, `do_epoll_wait`.
- [drivers/net/loopback.c](https://github.com/torvalds/linux/blob/master/drivers/net/loopback.c) — loopback xmit.
- [include/linux/skbuff.h](https://github.com/torvalds/linux/blob/master/include/linux/skbuff.h) — структура `sk_buff`.

Все они в [torvalds/linux](https://github.com/torvalds/linux) на GitHub. Версии могут чуть отличаться от вашего ядра — `uname -r` на проде, чтобы знать точную.

## Дальше

[Syscalls и ABI](syscalls-and-asm.md) — как именно user-space зовёт ядро. С ассемблером.
