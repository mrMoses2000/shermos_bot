import { useCallback, useEffect, useRef, useState } from "react";
import { apiGet, type ApiAuth } from "../api/client";
import Conversation, { type Person } from "../components/Conversation";
import Spinner from "../components/Spinner";
import { clock, dateKey, digits, ZONE } from "../format";

const REFRESH = 30000;
type Found = { items: Person[]; more: boolean; timezone: string };
const filters: Array<[string, (person: Person) => boolean]> = [
  ["Все", () => true],
  ["Ждут ответа", (person) => person.waits],
  ["Без замера", (person) => person.stage === "open"],
];

/** «сегодня, 14:03», «25 декабря, 09:10»: short, because the name stands beside it on a phone. */
function moment(at: string, zone: string) {
  const day = dateKey(at, zone) === dateKey(Date.now(), zone) ? "сегодня"
    : new Date(at).toLocaleDateString("ru-RU", { day: "numeric", month: "long", timeZone: zone });
  return `${day}, ${clock(at, zone)}`;
}

const opened = () => location.hash.match(/^#chats\/(\d{5,20})$/)?.[1] ?? "";

export default function Chats({ initData }: { initData: ApiAuth }) {
  const [people, setPeople] = useState<Person[] | null>(null);
  const [zone, setZone] = useState(ZONE);
  const [failed, setFailed] = useState(false);
  const [more, setMore] = useState(false);
  const [older, setOlder] = useState<Person[]>([]);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState(0);
  const [chat, setChat] = useState(opened);
  const shown = useRef(chat);
  const fromList = useRef(false);

  const load = useCallback(() => apiGet<Found>("/api/chats", initData)
    .then((data) => { setPeople(data.items); setMore(data.more); setZone(data.timezone); setFailed(false); })
    .catch(() => { setFailed(true); setPeople((old) => old ?? []); }), [initData]);

  useEffect(() => {
    void load();
    const timer = setInterval(() => { if (!document.hidden) void load(); }, REFRESH);
    const follow = () => {
      if (opened() === shown.current) return;
      fromList.current = !shown.current;
      shown.current = opened();
      setChat(shown.current);
    };
    window.addEventListener("hashchange", follow);
    return () => {
      clearInterval(timer);
      window.removeEventListener("hashchange", follow);
    };
  }, [load]);

  // The list holds the newest. When there are older ones, the server looks for them.
  const wanted = more ? query.trim() : "";
  useEffect(() => {
    setOlder([]);
    if (wanted.length < 2) return;
    let ignore = false;
    const timer = setTimeout(() => {
      apiGet<Found>("/api/chats?q=" + encodeURIComponent(wanted), initData)
        .then((data) => { if (!ignore) setOlder(data.items); })
        .catch(() => { if (!ignore) setFailed(true); });
    }, 300);
    return () => { ignore = true; clearTimeout(timer); };
  }, [wanted, initData]);

  /** One step back when it was opened from this list, so «Назад» on the phone never opens a closed conversation again. */
  function close() {
    if (!shown.current) return; // The second click of a fast double one.
    shown.current = "";
    setChat("");
    if (fromList.current) history.back();
    else history.replaceState(null, "", "#chats");
  }

  if (!people) return <Spinner />;
  const words = query.toLowerCase().trim();
  const number = digits(words);
  const known = new Set(people.map((person) => person.chat_id));
  const found = [...people, ...older.filter((person) => !known.has(person.chat_id))].filter((person) => !words
    || [person.name, person.phone, person.address, person.order, person.last_words].some((value) => value.toLowerCase().includes(words))
    || (number.length > 2 && digits(person.phone).includes(number)));
  const visible = found.filter(filters[filter][1]);

  return (
    <div className="page-stack">
      <div className="section-heading">
        <h1 className="section-title">Переписки</h1>
        <p className="section-subtitle">Все, кто писал боту в WhatsApp, и с замером, и без. Новые сверху.</p>
      </div>
      {failed && <p role="alert" className="error-banner">Не удалось загрузить переписки. Проверьте интернет, список обновится сам.</p>}
      {people.length > 0 && (
        <>
          <input className="form-input" type="search" aria-label="Поиск переписки" placeholder="Имя, телефон, адрес или изделие"
            value={query} onChange={(event) => setQuery(event.target.value)} />
          <div className="visit-filters" role="group" aria-label="Какие переписки показать">
            {filters.map(([label, fits], index) => (
              <button type="button" key={label} aria-pressed={filter === index} onClick={() => setFilter(index)}>
                {label} <span>{found.filter(fits).length}</span>
              </button>
            ))}
          </div>
        </>
      )}
      {visible.length > 0 && (
        <div className="sheet">
          {visible.map((person) => (
            <a className="talk" key={person.chat_id} href={"#chats/" + person.chat_id}>
              <h2>{person.name || person.phone}</h2>
              <time dateTime={person.last_at}>{moment(person.last_at, zone)}</time>
              <p>{[person.name && person.phone, person.colleague && "сотрудник", person.stage_words].filter(Boolean).join(", ")}
                {person.waits && <span className="talk-waits">, ждёт ответа</span>}</p>
              {person.last_words && <p className="talk-last">{person.last_words}</p>}
            </a>
          ))}
        </div>
      )}
      {more && !words && <p className="section-subtitle">Показаны последние {people.length}. Более старые найдёт поиск по имени, номеру или адресу.</p>}
      {!failed && visible.length === 0 && (
        <div className="empty-state"><p>{people.length ? "Таких переписок нет. Проверьте имя, номер или фильтр." : "Переписок пока нет. Первая появится, когда клиент напишет боту."}</p></div>
      )}
      {chat && <Conversation key={chat} base={"/api/chats/" + chat} initData={initData} onClose={close} />}
    </div>
  );
}
