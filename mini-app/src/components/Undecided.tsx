import { useEffect, useState } from "react";
import { apiGet, type ApiAuth } from "../api/client";
import { digits, moment, ZONE } from "../format";
import { useChat } from "./ChatHost";
import type { Person } from "./Conversation";

const REFRESH = 30000;
type Found = { items: Person[]; more: boolean; timezone: string };

/** Clients who wrote to the bot, but have no visit and no agreed order. Only the owner may ask for them.
 *  ``changed`` grows after each decision on the page: it may bring a client into the list or take him out. */
export function useUndecided(initData: ApiAuth, changed: number, owner = true) {
  const [found, setFound] = useState<Found | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!owner) return;
    let ignore = false;
    const load = () => apiGet<Found>("/api/chats?undecided=true", initData)
      .then((data) => { if (!ignore) { setFound(data); setFailed(false); } })
      .catch(() => { if (!ignore) setFailed(true); });
    void load();
    const timer = setInterval(() => { if (!document.hidden) void load(); }, REFRESH);
    return () => { ignore = true; clearInterval(timer); };
  }, [initData, owner, changed]);
  return { people: found?.items ?? [], loaded: Boolean(found), more: found?.more ?? false, zone: found?.timezone ?? ZONE, failed };
}

/** Who it is, where the talk stands and the last words. ``withOrder`` adds what was calculated for him. */
export function TalkLines({ person, zone, withOrder = false }: { person: Person; zone: string; withOrder?: boolean }) {
  const Name = withOrder ? "h3" : "h2";
  return (
    <>
      <Name>{person.name || person.phone}</Name>
      <time dateTime={person.last_at}>{moment(person.last_at, zone)}</time>
      <p>{[person.name && person.phone, person.colleague && "сотрудник", person.stage_words].filter(Boolean).join(", ")}
        {person.waits && <span className="talk-waits">, ждёт ответа</span>}</p>
      {withOrder && person.order && <p>{person.order}</p>}
      {person.last_words && <p className="talk-last">{person.last_words}</p>}
    </>
  );
}

export default function Undecided({ people, zone }: { people: Person[]; zone: string }) {
  const openChat = useChat();
  return (
    <div className="sheet">
      {people.map((person) => (
        <article className="talk" key={person.chat_id}>
          <TalkLines person={person} zone={zone} withOrder />
          <div className="links">
            <a href={"tel:+" + digits(person.phone)}>Позвонить</a>
            <a href={"https://wa.me/" + digits(person.phone)} target="_blank" rel="noreferrer">WhatsApp</a>
            <button type="button" onClick={() => openChat(`/api/chats/${person.chat_id}`)}>Переписка</button>
          </div>
        </article>
      ))}
    </div>
  );
}
