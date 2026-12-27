import { useEffect, useState } from "react";
import { apiGet, type ApiAuth } from "../api/client";
import { digits, moment, ZONE } from "../format";
import { useChat } from "./ChatHost";
import type { Person } from "./Conversation";

/** Clients who wrote to the bot, but have no visit and no agreed order. Only the owner may ask for them. */
export function useUndecided(initData: ApiAuth, owner = true) {
  const [found, setFound] = useState<{ items: Person[]; more: boolean; timezone: string } | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!owner) return;
    apiGet<{ items: Person[]; more: boolean; timezone: string }>("/api/chats?undecided=true", initData)
      .then(setFound).catch(() => setFailed(true));
  }, [initData, owner]);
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
