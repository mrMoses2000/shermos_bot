import { useState } from "react";
import type { ApiAuth } from "../api/client";
import { clock, dayInText } from "../format";
import Conversation from "./Conversation";
import type { Decide } from "./MeasurementCalendar";
import type { Followup } from "./useVisits";

type Props = { tasks: Followup[]; zone: string; busy: boolean; decide: Decide; initData: ApiAuth; owner: boolean };

export default function Followups({ tasks, zone, busy, decide, initData, owner }: Props) {
  const [chat, setChat] = useState(0);
  return (
    <div className="sheet">
      {tasks.map((task) => (
        <article className="row" key={task.last_id}>
          <div className="row-main">
            <h3>{task.name || "Клиент"}</h3>
            <p>+{task.chat_id} · последнее сообщение {dayInText(task.last_at, zone)}, {clock(task.last_at, zone)}</p>
          </div>
          <div className="acts">
            <a href={"https://wa.me/" + task.chat_id} className="btn btn-primary" target="_blank" rel="noreferrer">Открыть WhatsApp</a>
            {owner && <button type="button" className="btn btn-secondary" onClick={() => setChat(task.chat_id)}>Переписка</button>}
            <button className="btn btn-secondary" disabled={busy} onClick={() => decide(task.last_id, "dismiss")}>Закрыть задачу</button>
          </div>
        </article>
      ))}
      {chat > 0 && <Conversation base={`/api/chats/${chat}`} initData={initData} onClose={() => setChat(0)} />}
    </div>
  );
}
