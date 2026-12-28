import { useState } from "react";
import { apiPost, type ApiAuth } from "../api/client";
import { useLive } from "../api/useLive";
import { digits, moment, ZONE } from "../format";
import { useChat } from "./ChatHost";
import type { Person } from "./Conversation";

/** ``need``: what a person has to do about him, answer or write first. ``task``: our message that he has left without an answer. */
export type Contact = Person & { task: number | null; need: "answer" | "word" | "" };

/** Clients who wrote to the bot, but have no visit and no agreed order. Only the owner may ask for them.
 *  ``changed`` grows after each decision on the page: it may bring a client into the list or take him out.
 *  The server puts those first who wait for an answer, then those who have gone silent, then the rest. */
export function useUndecided(initData: ApiAuth, changed: number, owner = true) {
  const [closed, setClosed] = useState<number[]>([]);
  const { data, failed } = useLive<{ items: Contact[]; more: boolean; timezone: string }>(
    owner ? "/api/chats?undecided=true" : null, initData, 15000, changed + closed.length);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");

  async function close({ task, stage }: Contact) {
    if (busy) return;
    setBusy(true);
    setMessage("");
    try {
      await apiPost(`/api/measurements/followups/${task}/dismiss`, initData, {});
      setClosed((old) => [...old, task!]);
      // A client with an agreed order was here only because of the task.
      setMessage("Задача закрыта." + (stage === "open" ? " Клиент остаётся в разделе «Заказы», вкладка «Без замера»." : ""));
    } catch {
      setMessage("Задача не закрылась. Повторите через минуту.");
    } finally {
      setBusy(false);
    }
  }

  const people = (data?.items ?? [])
    .map((person): Contact => (person.task != null && closed.includes(person.task) ? { ...person, task: null, need: "" } : person));
  return { people, loaded: Boolean(data), more: data?.more ?? false, zone: data?.timezone ?? ZONE, failed, busy, message, setMessage, close };
}

type Props = { people: Contact[]; zone: string; busy: boolean; onClose: (person: Contact) => void; details?: boolean };

/** ``details`` adds what was calculated for him and the last words. */
export default function Undecided({ people, zone, busy, onClose, details = false }: Props) {
  const openChat = useChat();
  return (
    <div className="sheet">
      {people.map((person) => {
        const phone = <a href={"tel:+" + digits(person.phone)}>{person.phone}</a>;
        return (
          <article className="row contact" key={person.chat_id}>
            <div className="row-main">
              <h3>{person.name || phone}</h3>
              <p>{person.name && <>{phone}, </>}{person.stage_words}</p>
              {details && person.order && <p>{person.order}</p>}
              {details && person.last_words && <p className="contact-last">{person.last_words}</p>}
              <p>
                {person.waits ? <strong>Ждёт ответа. </strong> : person.task != null && <strong>Пора написать. </strong>}
                Последнее сообщение {moment(person.last_at, zone)}
              </p>
            </div>
            <div className="acts">
              <a href={"https://wa.me/" + digits(person.phone)} className="btn btn-primary" target="_blank" rel="noreferrer">Открыть WhatsApp</a>
              <button type="button" className="btn btn-secondary" onClick={() => openChat(`/api/chats/${person.chat_id}`)}>Переписка</button>
              {person.task != null && (
                <button type="button" className="btn btn-secondary" disabled={busy} onClick={() => onClose(person)}>Закрыть задачу</button>
              )}
            </div>
          </article>
        );
      })}
    </div>
  );
}
