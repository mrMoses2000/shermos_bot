import { useEffect, useRef, useState } from "react";
import { apiGet, type ApiAuth } from "../api/client";
import { useLive } from "../api/useLive";
import Conversation, { type Person } from "../components/Conversation";
import Spinner from "../components/Spinner";
import { digits, moment } from "../format";

type Found = { items: Person[]; more: boolean; timezone: string };
const filters: Array<[string, (person: Person) => boolean]> = [
  ["Все", () => true],
  ["Ждут ответа", (person) => person.waits],
  ["Без замера", (person) => person.stage === "open" && !person.colleague],
];

const opened = () => location.hash.match(/^#chats\/(\d{5,20})$/)?.[1] ?? "";

export default function Chats({ initData }: { initData: ApiAuth }) {
  const { data, failed } = useLive<Found>("/api/chats", initData, 10000);
  const [older, setOlder] = useState<Person[]>([]);
  const [lost, setLost] = useState(false);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState(0);
  const [chat, setChat] = useState(opened);
  const shown = useRef(chat);
  const fromList = useRef(false);

  useEffect(() => {
    const follow = () => {
      if (opened() === shown.current) return;
      fromList.current = !shown.current;
      shown.current = opened();
      setChat(shown.current);
    };
    window.addEventListener("hashchange", follow);
    return () => window.removeEventListener("hashchange", follow);
  }, []);

  // The list holds the newest. When there are older ones, the server looks for them.
  const wanted = data?.more ? query.trim() : "";
  useEffect(() => {
    setOlder([]);
    setLost(false);
    if (wanted.length < 2) return;
    let ignore = false;
    const timer = setTimeout(() => {
      apiGet<Found>("/api/chats?q=" + encodeURIComponent(wanted), initData)
        .then((found) => { if (!ignore) setOlder(found.items); })
        .catch(() => { if (!ignore) setLost(true); });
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

  if (!data && !failed) return <Spinner />;
  const people = data?.items ?? [];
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
      {(failed || lost) && <p role="alert" className="error-banner">Не удалось загрузить переписки. Проверьте интернет, список обновится сам.</p>}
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
              <time dateTime={person.last_at}>{moment(person.last_at, data?.timezone)}</time>
              <p>{[person.name && person.phone, person.colleague && "сотрудник", person.stage_words].filter(Boolean).join(", ")}
                {person.waits && <span className="talk-waits">, ждёт ответа</span>}</p>
              {person.last_words && <p className="talk-last">{person.last_words}</p>}
            </a>
          ))}
        </div>
      )}
      {data?.more && !words && <p className="section-subtitle">Показаны последние {people.length}. Более старые найдёт поиск по имени, номеру или адресу.</p>}
      {!failed && !lost && visible.length === 0 && (
        <div className="empty-state"><p>{people.length ? "Таких переписок нет. Проверьте имя, номер или фильтр." : "Переписок пока нет. Первая появится, когда клиент напишет боту."}</p></div>
      )}
      {chat && <Conversation key={chat} base={"/api/chats/" + chat} initData={initData} onClose={close} />}
    </div>
  );
}
