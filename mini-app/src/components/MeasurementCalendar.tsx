import OrderStatusBadge from "./OrderStatusBadge";



export type Measurement = {
  id: number;
  scheduled_time: string;
  address: string;
  status: string;
  client_name?: string;
  client_phone?: string;
  pending_reschedule_at?: string;
  order_request_id?: string;
};

function formatDateKey(value: string, zone: string) {
  return new Date(value).toLocaleDateString("ru-RU", {
    day: "2-digit",
    month: "long",
    timeZone: zone,
    weekday: "long"
  });
}

function formatTime(value: string, zone: string) {
  return new Date(value).toLocaleTimeString("ru-RU", {
    hour: "2-digit",
    hour12: false,
    minute: "2-digit",
    timeZone: zone
  });
}

type Props = {
  items: Measurement[];
  zone: string;
  busy: boolean;
  decide: (id: number, action: string, value?: string) => void;
};

export default function MeasurementCalendar({ items, zone, busy, decide }: Props) {
  const groups = items.reduce<Record<string, Measurement[]>>((acc, item) => {
    const key = formatDateKey(item.scheduled_time, zone);
    acc[key] = [...(acc[key] || []), item];
    return acc;
  }, {});

  return (
    <div className="measurement-list">
      {Object.entries(groups).map(([date, measurements]) => (
        <section className="date-group" key={date}>
          <h2 className="date-separator">{date}</h2>
          {measurements.map((item) => (
            <article className="measurement-card" key={item.id}>
              <div className="measurement-topline">
                <strong className="measurement-time">{formatTime(item.scheduled_time, zone)}</strong>
                <OrderStatusBadge status={item.status} />
              </div>
              <p>Замер №{item.id} {item.order_request_id && " · Заказ " + item.order_request_id.slice(0,8)}</p>
              <strong>{item.client_name}</strong> {item.client_phone}
              <p className="measurement-address">{item.address || "Адрес не указан"}</p>
              {["scheduled","confirmed"].includes(item.status) && <>
                {item.pending_reschedule_at && <p>Ждём ответа клиента на перенос · {formatDateKey(item.pending_reschedule_at, zone)}, {formatTime(item.pending_reschedule_at, zone)}</p>}
                <div className="visit-actions">
                  {item.status === "scheduled" && !item.pending_reschedule_at &&
                    <button className="btn btn-primary" disabled={busy} onClick={() => decide(item.id, "confirm")}>Подтвердить</button>}
                  {item.status === "confirmed" && !item.pending_reschedule_at &&
                    <button className="btn btn-secondary" disabled={busy} onClick={() => decide(item.id, "complete")}>Замер выполнен</button>}
                  <details>
                    <summary>Предложить перенос</summary>
                    <form onSubmit={event => {
                      event.preventDefault();
                      decide(item.id, "proposal", String(new FormData(event.currentTarget).get("slot")));
                    }}>
                      <input className="form-input" aria-label="Новые дата и время" name="slot" required type="datetime-local" step="900" />
                      <button disabled={busy} className="btn btn-primary">Предложить клиенту</button>
                    </form>
                  </details>
                </div>
              </>}
            </article>
          ))}
        </section>
      ))}
    </div>
  );
}
