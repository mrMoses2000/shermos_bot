# Сеть Docker: bridge, iptables, conntrack

## Что мы изучаем и зачем

Когда `shermos-worker` (на хосте) делает `connect(("127.0.0.1", 5432))`, ядро через DNAT-правило переписывает destination на `172.17.0.2:5432` — IP контейнера postgres внутри bridge-сети. На обратном пути conntrack применяет противоположное преобразование. Между этими двумя точками — целый зоопарк ядерных механизмов: bridge-driver, veth-пары, network namespaces, netfilter-хуки, conntrack-таблицы.

Эта глава — «прикладная» версия [«Пути пакета»](../02-os-and-network/packet-journey.md), привязанная к контейнерам. Мы пройдём один пакет от worker'а до postgres-контейнера и обратно, с конкретными именами интерфейсов и iptables-цепочек.

## Определения

!!! note "Ключевые понятия"
    **veth pair** — пара виртуальных сетевых интерфейсов, как два конца провода. Один конец живёт в одном net-namespace, другой — в другом. Реализована в [drivers/net/veth.c](https://github.com/torvalds/linux/blob/master/drivers/net/veth.c).
    
    **bridge** — software switch в ядре ([net/bridge/](https://github.com/torvalds/linux/tree/master/net/bridge)). Пересылает кадры между интерфейсами по MAC (как настоящий L2-switch). Docker делает `docker0` именно bridge-устройством.
    
    **network namespace (netns)** — изолированный сетевой стек: свой набор интерфейсов, своя routing-table, свой conntrack, свой iptables. Создаётся через `clone(CLONE_NEWNET)` в ядре.
    
    **netfilter** — фреймворк хуков в сетевом стеке ядра ([net/netfilter/](https://github.com/torvalds/linux/tree/master/net/netfilter)). iptables/nftables — пользовательские утилиты, манипулирующие таблицами правил netfilter.
    
    **conntrack** — таблица отслеживания соединений в ядре. Каждое исходящее соединение записывается; ответный пакет ищется в conntrack, чтобы применить обратное преобразование (un-NAT).
    
    **MASQUERADE** — особая форма SNAT: source IP пакета заменяется на IP исходящего интерфейса. Используется, когда мы не знаем заранее, какой это будет IP.
    
    **DNAT** (destination NAT) — переписывание destination-адреса. Используется для проброса портов: пакет на `host:5432` превращается в пакет на `172.17.0.2:5432`.

## Часть А. Что такое `docker0`

### А.1. Создание

Когда вы устанавливаете docker и запускаете daemon (`systemctl start docker`), он первым делом создаёт bridge-интерфейс `docker0`. Под капотом это эквивалент:

```bash
ip link add name docker0 type bridge
ip addr add 172.17.0.1/16 dev docker0
ip link set docker0 up
```

Только daemon делает это через **netlink**: открывает `AF_NETLINK`-сокет, шлёт сообщение `RTM_NEWLINK` с `IFLA_INFO_KIND = "bridge"`. Соответствующий обработчик в ядре — [net/bridge/br_device.c](https://github.com/torvalds/linux/blob/master/net/bridge/br_device.c) — создаёт `struct net_bridge` и регистрирует `net_device` со специальными `ndo_*`-операциями.

Bridge ведёт себя как L2-switch: он держит **forwarding database (FDB)** — таблицу `MAC → port` (где «port» — это интерфейс-член bridge'а). Когда на bridge приходит фрейм:

1. Запоминает source MAC ↔ входящий port (изучение).
2. Если destination MAC уже в FDB — отправляет на соответствующий port.
3. Иначе — flood'ит на все port'ы, кроме входящего.

### А.2. IP

`172.17.0.1/16` — это адрес самого `docker0` на хосте. Он же — default gateway для всех контейнеров на дефолтной сети. Контейнеры получают `172.17.0.X/16` (X=2,3,4,…), их default route — через `172.17.0.1`.

В user-defined bridge сетях (Compose делает их по умолчанию) подсеть выбирается из 172.17, 172.18, 172.19 и т.д. У нашего compose-проекта обычно `172.18.0.0/16` (пока кто-то ещё не занял этот диапазон).

## Часть Б. veth-пара как «провод»

### Б.1. Что это

Когда docker запускает контейнер, он:

1. Создаёт **новый network namespace** для него.
2. Создаёт пару `veth` — два интерфейса, между которыми пакеты прозрачно переходят. Пара выглядит как «провод»: всё, что отправлено в один конец, выходит из другого.

Команды-эквиваленты:

```bash
# создать пару veth0 ↔ veth1
ip link add veth0 type veth peer name veth1

# запихнуть veth1 в netns контейнера (PID 12345)
ip link set veth1 netns 12345

# в netns контейнера переименовать в eth0 и поднять
nsenter -t 12345 -n ip link set veth1 name eth0
nsenter -t 12345 -n ip link set eth0 up
nsenter -t 12345 -n ip addr add 172.17.0.2/16 dev eth0

# на хосте — добавить veth0 в bridge docker0 и поднять
ip link set veth0 master docker0
ip link set veth0 up
```

После этого пакет, отправленный из контейнера через `eth0`, выходит на хосте из `veth0`, который член `docker0`, — bridge видит фрейм, ищет MAC в FDB, форвардит дальше.

Реализация — [drivers/net/veth.c:veth_xmit](https://github.com/torvalds/linux/blob/master/drivers/net/veth.c). Короткая функция, которая просто кладёт `sk_buff` в RX-очередь второго конца. Никаких драйверов, никаких прерываний — пакет летит из netns в netns синхронно (с возможным forwarding в softirq).

### Б.2. Как увидеть

На хосте `ip link show` покажет:

```
3: docker0: <BROADCAST,MULTICAST,UP,LOWER_UP> ...
4: vethABCD@if3: <BROADCAST,MULTICAST,UP,LOWER_UP> master docker0 ...
```

`vethABCD@if3` — это «наш» конец, `if3` — индекс другого конца. `master docker0` означает «член bridge'а docker0».

Внутри контейнера `ip link show`:

```
3: eth0@if4: <BROADCAST,MULTICAST,UP,LOWER_UP> ...
```

Интерфейс другого конца — `if4` (на хосте), что соответствует `vethABCD`.

## Часть В. iptables-NAT

Самое интересное — как пакет на `127.0.0.1:5432` хоста попадает в контейнер `172.17.0.2:5432`.

### В.1. Цепочки в `nat` таблице

Когда docker daemon стартует и контейнер с `-p 127.0.0.1:5432:5432` запускается, daemon добавляет правила в iptables. Реальный вывод `iptables -t nat -S` (упрощённо):

```
-P PREROUTING ACCEPT
-P OUTPUT ACCEPT
-P POSTROUTING ACCEPT

-N DOCKER

# любой пакет с PREROUTING, не на loopback — в DOCKER
-A PREROUTING -m addrtype --dst-type LOCAL -j DOCKER

# то же самое для пакетов, локально сгенерированных
-A OUTPUT -m addrtype --dst-type LOCAL -j DOCKER

# SNAT исходящего из контейнеров наружу
-A POSTROUTING -s 172.17.0.0/16 ! -o docker0 -j MASQUERADE
-A POSTROUTING -s 172.17.0.2/32 -d 172.17.0.2/32 -p tcp --dport 5432 -j MASQUERADE

# Проброс порта 5432 → контейнер
-A DOCKER -i docker0 -j RETURN
-A DOCKER ! -i docker0 -p tcp -m tcp --dport 5432 -d 127.0.0.1 \
   -j DNAT --to-destination 172.17.0.2:5432
```

Что это значит:

- **DNAT в DOCKER chain.** Любой TCP-пакет на `127.0.0.1:5432`, пришедший НЕ из bridge `docker0` (т.е. локально с хоста), переписывается: destination становится `172.17.0.2:5432`.
- **MASQUERADE в POSTROUTING.** На обратном пути или для исходящего из контейнера — source IP заменяется на IP исходящего интерфейса. Это нужно, чтобы хост (или удалённая сторона) видели «знакомый» source.

Хук-точки этих цепочек в ядре: `PREROUTING` срабатывает в `ip_rcv` (входящий), `OUTPUT` — в `ip_local_out` (для пакетов от локальных сокетов хоста), `POSTROUTING` — прямо перед отправкой в драйвер.

### В.2. Где это реализовано

Документация — [iptables-nat](https://www.netfilter.org/documentation/HOWTO/NAT-HOWTO.html). Сам хук — [net/netfilter/nf_nat_core.c](https://github.com/torvalds/linux/blob/master/net/netfilter/nf_nat_core.c). Когда правило срабатывает, ядро вызывает `nf_nat_packet`, который меняет IP/TCP-заголовки и пересчитывает контрольные суммы.

## Часть Г. conntrack — память о соединениях

Без conntrack DNAT не имел бы смысла. Когда в `PREROUTING` пакет переписывается, ядро не запоминает «эту замену я применил». Вместо этого оно **запоминает соединение целиком** в таблице conntrack:

```c
/* net/netfilter/nf_conntrack_core.c */
struct nf_conn {
    struct nf_conntrack_tuple_hash tuplehash[IP_CT_DIR_MAX];
    /* tuplehash[ORIGINAL] — как видел пакет на входе    */
    /* tuplehash[REPLY] — как должен выглядеть обратный  */
    unsigned long status;
    u16 cpu;
    /* ... */
};
```

Каждое соединение — это `struct nf_conn`, индексируется через 5-tuple `(proto, src_ip, src_port, dst_ip, dst_port)`. Хранится в hash-table `nf_conntrack_hash`, размер которой — `nf_conntrack_buckets` (по умолчанию `min(16384, RAM/16384)`). Источник: [net/netfilter/nf_conntrack_core.c](https://github.com/torvalds/linux/blob/master/net/netfilter/nf_conntrack_core.c).

### Г.1. Что записывается в conntrack

Для нашего worker → postgres:

- ORIGINAL tuple: `tcp 127.0.0.1:54321 → 127.0.0.1:5432`
- REPLY tuple (после DNAT): `tcp 172.17.0.2:5432 → 127.0.0.1:54321`

Когда postgres отвечает, его пакет `src=172.17.0.2:5432 dst=127.0.0.1:54321` приходит в `PREROUTING`. Ядро ищет в conntrack соединение по REPLY-tuple — находит — применяет **обратный NAT**: src переписывается обратно на `127.0.0.1:5432`. Worker получает «ответ от localhost».

### Г.2. Когда conntrack «забывает»

Записи имеют timeout:

- **TCP ESTABLISHED** — `nf_conntrack_tcp_timeout_established` = 5 дней по умолчанию (5 × 24 × 3600 секунд).
- **TCP TIME_WAIT** — 120 секунд.
- **UDP** — 30 секунд.
- **ICMP** — 30 секунд.

Можно посмотреть/поменять: `cat /proc/sys/net/netfilter/nf_conntrack_tcp_timeout_established`.

### Г.3. Conntrack table full

Если в системе очень много соединений, hash-table переполняется. В dmesg появляется `nf_conntrack: table full, dropping packet`. Тогда новые соединения дропаются. У нас на проде — единицы тысяч соединений, не страшно. На бэкенд-сервере с миллионом одновременных коннектов — больно.

## Часть Д. Полный путь: worker → postgres

Соединим всё: worker (PID 1234, на хосте) делает `connect(("127.0.0.1", 5432))`.

```mermaid
sequenceDiagram
    participant W as worker (host netns)
    participant K1 as kernel (host)
    participant CT as conntrack
    participant L as lo / docker0
    participant K2 as kernel (container netns)
    participant P as postgres (container)
    
    W->>K1: connect(127.0.0.1:5432)
    K1->>K1: route lookup → lo
    K1->>K1: ip_local_out → OUTPUT chain
    K1->>K1: DOCKER chain → DNAT to 172.17.0.2:5432
    K1->>CT: conntrack: insert ORIGINAL/REPLY tuples
    K1->>K1: re-route → docker0 / veth pair
    K1->>L: send via veth (host end)
    L->>K2: arrive via veth (container end = eth0)
    K2->>P: tcp_v4_rcv → postgres backend
    P-->>K2: SYN-ACK
    K2-->>K1: через veth обратно
    K1->>CT: conntrack lookup → REPLY-tuple match
    K1->>K1: un-DNAT → src=127.0.0.1:5432
    K1-->>W: SYN-ACK от 127.0.0.1:5432
```

По шагам:

1. **`connect(("127.0.0.1", 5432))`** в worker. Ядро создаёт `struct sock`, выбирает src-port (например, 54321), формирует SYN-пакет.

2. **routing decision.** Destination `127.0.0.1` → выходящий интерфейс `lo`. Пакет идёт в `ip_local_out`.

3. **OUTPUT hook.** Ядро вызывает netfilter-цепочки `OUTPUT/nat`. Срабатывает `-A OUTPUT ... -j DOCKER`, потом `-A DOCKER ... -d 127.0.0.1 -p tcp --dport 5432 -j DNAT --to-destination 172.17.0.2:5432`. Destination переписан.

4. **conntrack.** Создаётся `struct nf_conn` с обоими tuple'ами.

5. **re-routing.** После DNAT destination изменился — ядро снова делает route lookup. Теперь `172.17.0.2/16` достижим через `docker0`. Пакет идёт через `docker0`.

6. **bridge → veth.** Bridge видит destination MAC (gateway с MAC контейнера, узнан через ARP), отправляет фрейм в veth-член. veth-driver кладёт `sk_buff` сразу в RX-очередь другого конца, который живёт в netns контейнера.

7. **внутри netns контейнера.** Это уже отдельный сетевой стек. `eth0` принимает пакет, ip_rcv, route lookup (это «свой» IP), tcp_v4_rcv, находит postgres-сокет на 5432.

8. **postgres отвечает.** Backend пишет SYN-ACK, src=172.17.0.2:5432, dst=127.0.0.1:54321 (это сохранилось в TCP-сокете). Пакет уходит через `eth0` контейнера, через veth обратно на хост.

9. **обратный путь.** Пакет приходит на `docker0`, дальше в `ip_rcv` хоста. Перед routing — PREROUTING hook. Conntrack находит соединение по REPLY-tuple, ставит на `sk_buff` метку `IP_CT_IS_REPLY`. Применяется **обратный NAT**: src=172.17.0.2:5432 → src=127.0.0.1:5432.

10. **доставка worker'у.** Routing: dst=127.0.0.1 → ip_local_deliver → tcp_v4_rcv → находит TCP-сокет worker'а (по 4-tuple `127.0.0.1:54321 ↔ 127.0.0.1:5432`) → wakeup.

Worker видит «ответ от localhost», понятия не имея о DNAT'е и veth'ах.

🔬 **Где смотреть в исходниках:** [net/ipv4/ip_input.c](https://github.com/torvalds/linux/blob/master/net/ipv4/ip_input.c) для PREROUTING, [net/ipv4/ip_output.c](https://github.com/torvalds/linux/blob/master/net/ipv4/ip_output.c) для OUTPUT/POSTROUTING, [net/netfilter/nf_conntrack_core.c](https://github.com/torvalds/linux/blob/master/net/netfilter/nf_conntrack_core.c) для conntrack, [net/bridge/br_forward.c](https://github.com/torvalds/linux/blob/master/net/bridge/br_forward.c) для bridge-forwarding.

## Часть Е. DNS внутри user-defined bridge сетей

В compose-сетях есть встроенный DNS. Внутри контейнера:

```
$ cat /etc/resolv.conf
nameserver 127.0.0.11
options ndots:0
```

`127.0.0.11` — это **embedded DNS server**, который слушает docker daemon из своего пространства, а трафик пробрасывается через iptables в host'ы кишки. Когда контейнер делает `getaddrinfo("postgres", ...)`, glibc/musl шлёт UDP на `127.0.0.11:53`, и docker отвечает «172.18.0.2».

Реализация в [moby/libnetwork](https://github.com/moby/moby/tree/master/libnetwork). Имя контейнера + alias из `network`-блока compose автоматически попадают в эту резолвер-табличку.

🧪 **Тонкость:** DNS работает только **внутри netns контейнера**. На хосте `getent hosts postgres` ничего не даст. Поэтому из systemd-сервиса на хосте мы вынуждены ходить по `127.0.0.1:5432` через port mapping, а не по «postgres».

## В нашем проекте

| Что | Где | Как работает |
|-----|-----|--------------|
| connect к Postgres | [src/db/postgres.py](../../../src/db/postgres.py) | DSN `postgres://shermos:***@127.0.0.1:5432/shermos_bot` → DNAT через docker DOCKER chain → 172.18.0.2:5432 |
| connect к Redis | [src/db/redis_client.py](../../../src/db/redis_client.py) | DSN `redis://127.0.0.1:6379/0` → DNAT → 172.18.0.3:6379 |
| connect к bridge | [src/bot/whatsapp_sender.py](../../../src/bot/whatsapp_sender.py) | `127.0.0.1:3001` → ходит через `lo` (bridge на хосте, не в контейнере) |
| ingress от bridge | [src/api/routes_whatsapp.py](../../../src/api/routes_whatsapp.py) | tcp `127.0.0.1:9443`, тоже через `lo` |

API и worker — на хосте, не в контейнере. Поэтому к bridge-сервисам трафик идёт через `lo` (loopback), а к Postgres/Redis — через DNAT и `docker0`. Это два разных пути с разными latency.

## Что попробовать

!!! example "Команды на проде"
    ```bash
    # 1) Видим bridge и подключенных members
    ip link show docker0
    bridge link show
    
    # 2) IP контейнера postgres
    docker inspect shermos_bot-postgres-1 \
      --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}'
    
    # 3) В каком netns живёт контейнер
    docker inspect shermos_bot-postgres-1 --format '{{.State.Pid}}'
    sudo nsenter -t <PID> -n ip addr
    sudo nsenter -t <PID> -n ip route
    
    # 4) NAT-правила Docker'а
    sudo iptables -t nat -L DOCKER -n -v --line-numbers
    sudo iptables -t nat -L POSTROUTING -n -v --line-numbers
    
    # 5) Активные соединения worker'а к Postgres
    sudo conntrack -L | grep 5432
    
    # 6) Прозрачный tcpdump на bridge
    sudo tcpdump -i docker0 -n -c 20 port 5432
    
    # 7) Tcpdump на loopback (для bridge ↔ API)
    sudo tcpdump -i lo -n -c 20 port 9443
    
    # 8) Сколько conntrack-записей вообще
    sudo conntrack -C
    cat /proc/sys/net/netfilter/nf_conntrack_count
    cat /proc/sys/net/netfilter/nf_conntrack_max
    
    # 9) FDB bridge'а — какие MAC он видит
    bridge fdb show br docker0
    
    # 10) DNS внутри контейнера
    docker exec -it shermos_bot-postgres-1 cat /etc/resolv.conf
    docker exec -it shermos_bot-postgres-1 getent hosts redis
    ```

## Контрольные вопросы

1. Почему `127.0.0.1:5432` на хосте «достигает» контейнерный postgres, хотя контейнер в другом netns?
2. Что произойдёт, если удалить правило DOCKER из `iptables -t nat`? Какие именно соединения сломаются?
3. Чем veth отличается от `tap`/`tun`? Когда что применяют?
4. Видит ли postgres-контейнер реальный source IP клиента (worker'а на хосте) или подменённый?
5. Что покажет `conntrack -L | grep 5432` в момент, когда worker простаивает с `pool_size=10` к Postgres?

## Дальше

[Baileys и WhatsApp Web protocol](../04-bridge/baileys.md).
