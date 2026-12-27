import { useState, type FormEvent } from "react";
import type { ApiAuth } from "../api/client";
import { clock, dayLabel, digits, span } from "../format";
import ConfirmButton from "./ConfirmButton";
import Conversation from "./Conversation";
import OrderStatusBadge from "./OrderStatusBadge";
import ReschedulePanel from "./ReschedulePanel";

export type Measurement = {
  id: number;
  scheduled_time: string;
  address: string;
  status: string;
  client_name?: string;
  client_phone?: string;
  pending_reschedule_at?: string | null;
  pending_address?: string | null;
  order_request_id?: string | null;
  notes?: string | null;
  preview?: string;
};

export type Decide = (id: number, action: string, body?: Record<string, unknown>) => void;

export const isActive = (visit: Measurement) => ["scheduled", "confirmed"].includes(visit.status);

type CardProps = {
  visit: Measurement;
  zone: string;
  busy: boolean;
  decide: Decide;
  initData?: ApiAuth;
  next?: boolean;
  withDay?: boolean;
};

export function VisitCard({ visit, zone, busy, decide, initData, next = false, withDay = false }: CardProps) {
  const [panel, setPanel] = useState<"move" | "cancel" | null>(null);
  const [reason, setReason] = useState("");
  const [chat, setChat] = useState(false);
  const remaining = Date.parse(visit.scheduled_time) - Date.now();
  const active = isActive(visit);
  const past = remaining <= 0;
  const waiting = Boolean(visit.pending_reschedule_at);
  const phone = digits(visit.client_phone);
  const toggle = (name: "move" | "cancel") => setPanel((current) => (current === name ? null : name));

  function cancel(event: FormEvent) {
    event.preventDefault();
    if (!reason.trim()) return;
    setPanel(null);
    decide(visit.id, "cancel", { reason: reason.trim() });
  }

  return (
    <article className={`visit${next ? " is-next" : ""}${active ? "" : " is-closed"}`} aria-label={`Замер №${visit.id}`}>
      <div className="visit-when">
        <strong>{clock(visit.scheduled_time, zone)}</strong>
        {withDay && <span>{dayLabel(visit.scheduled_time, zone)}</span>}
        {active && !past && remaining <= 7200000 && <span className="visit-soon">До выезда {span(remaining)}</span>}
      </div>
      <div className="visit-main">
        <div className="visit-head">
          <h3>{visit.address || "Адрес не указан"}</h3>
          <OrderStatusBadge status={visit.status} />
        </div>
        <p className="visit-who">{visit.client_name || "Клиент"} · замер №{visit.id}</p>
        {active && visit.notes && <p className="note">{visit.notes}</p>}
        <div className="links">
          {phone && <a href={"tel:+" + phone}>Позвонить</a>}
          {phone && <a href={"https://wa.me/" + phone} target="_blank" rel="noreferrer">WhatsApp</a>}
          {initData && <button type="button" onClick={() => setChat(true)}>Переписка</button>}
          {visit.preview && <a href={visit.preview} target="_blank" rel="noreferrer">Проект и размеры</a>}
        </div>
        {chat && initData && <Conversation base={`/api/measurements/${visit.id}/chat`} initData={initData} onClose={() => setChat(false)} />}

        {active && visit.pending_address && (
          <div className="ask-client">
            <p>Клиент просит приехать по другому адресу</p>
            <strong>{visit.pending_address}</strong>
            {past ? (
              <p role="alert">Время замера прошло. Согласовать адрес уже нельзя. Свяжитесь с клиентом.</p>
            ) : (
              <div className="acts">
                <button className="btn btn-primary" disabled={busy}
                  onClick={() => decide(visit.id, "address", { accept: true, address: visit.pending_address })}>Принять адрес</button>
                <button className="btn btn-secondary" disabled={busy}
                  onClick={() => decide(visit.id, "address", { accept: false, address: visit.pending_address })}>Отклонить</button>
              </div>
            )}
          </div>
        )}
        {active && !visit.pending_address && visit.pending_reschedule_at && (
          <p className="note">Ждём ответа клиента: {dayLabel(visit.pending_reschedule_at, zone)}, {clock(visit.pending_reschedule_at, zone)}</p>
        )}
        {active && !visit.pending_address && past && visit.status === "confirmed" && !waiting && (
          <p className="note">Время замера прошло. Отметьте, что замер выполнен, или назначьте новое время.</p>
        )}
        {active && !visit.pending_address && past && visit.status === "scheduled" && (
          <p className="note">Время замера прошло, а запись не подтверждена. Предложите новое время или отмените замер.</p>
        )}

        {active && (
          <div className="acts">
            {!visit.pending_address && !waiting && visit.status === "scheduled" && !past && (
              <button className="btn btn-primary" disabled={busy} onClick={() => decide(visit.id, "confirm")}>Подтвердить</button>
            )}
            {!visit.pending_address && !waiting && visit.status === "confirmed" && past && (
              <ConfirmButton tone="primary" label="Замер выполнен" disabled={busy}
                question="Завершить замер? Клиент получит сообщение." confirmLabel="Да, выполнен"
                onConfirm={() => decide(visit.id, "complete")} />
            )}
            {!visit.pending_address && (
              <button type="button" className="btn btn-secondary" aria-expanded={panel === "move"} onClick={() => toggle("move")}>
                {waiting ? "Предложить другое время" : "Перенести"}
              </button>
            )}
            <button type="button" className="btn btn-quiet-stop" aria-expanded={panel === "cancel"} onClick={() => toggle("cancel")}>
              Отменить замер
            </button>
          </div>
        )}
        {active && panel === "move" && !visit.pending_address && (
          <ReschedulePanel initData={initData} zone={zone} busy={busy}
            onPropose={(date, time) => { setPanel(null); decide(visit.id, "proposal", { date, time }); }} />
        )}
        {active && panel === "cancel" && (
          <form className="move" onSubmit={cancel}>
            <label className="form-group">
              <span className="form-label">Причина. Её увидит клиент</span>
              <input className="form-input" value={reason} onChange={(event) => setReason(event.target.value)}
                autoFocus required maxLength={250} placeholder="Например: мастер заболел" />
            </label>
            <div className="acts">
              <button disabled={busy || !reason.trim()} className="btn btn-stop">Отменить и сообщить</button>
              <button type="button" className="btn btn-secondary" onClick={() => setPanel(null)}>Не отменять</button>
            </div>
          </form>
        )}
      </div>
    </article>
  );
}

type Props = { items: Measurement[]; zone: string; busy: boolean; decide: Decide; initData?: ApiAuth };

export default function MeasurementCalendar({ items, zone, busy, decide, initData }: Props) {
  const next = items.filter((item) => isActive(item) && Date.parse(item.scheduled_time) > Date.now())
    .sort((a, b) => Date.parse(a.scheduled_time) - Date.parse(b.scheduled_time))[0];
  const groups = new Map<string, Measurement[]>();
  for (const item of items) {
    const key = dayLabel(item.scheduled_time, zone);
    groups.set(key, [...(groups.get(key) ?? []), item]);
  }
  return (
    <div className="days">
      {[...groups].map(([day, visits]) => (
        <section key={day}>
          <h2>{day}</h2>
          <div className="sheet">
            {visits.map((visit) => (
              <VisitCard key={visit.id} visit={visit} zone={zone} busy={busy} decide={decide}
                initData={initData} next={visit.id === next?.id} />
            ))}
          </div>
        </section>
      ))}
    </div>
  );
}
