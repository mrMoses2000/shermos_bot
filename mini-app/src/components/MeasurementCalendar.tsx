import OrderStatusBadge from "./OrderStatusBadge";

export type Measurement = {
  id: number;
  scheduled_time: string;
  address: string;
  status: string;
  client_name?: string;
  client_phone?: string;
  pending_reschedule_at?: string;
  pending_address?: string | null;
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
  decide: (id: number, action: string, body?: Record<string, unknown>) => void;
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
          {measurements.map((item) => {
            const remaining = Date.parse(item.scheduled_time) - Date.now();
            const active = ["scheduled","confirmed"].includes(item.status);
            return (
            <article className="measurement-card" key={item.id}>
              <div className="measurement-topline">
                <strong className="measurement-time">{formatTime(item.scheduled_time, zone)}</strong>
                {active && remaining >= 0 && remaining <= 7200000 && <span className="badge badge-warning">До выезда ≤ 2 ч</span>}
                <OrderStatusBadge status={item.status} />
              </div>
              <p className="section-subtitle">Замер №{item.id} {item.order_request_id && " · Заказ " + item.order_request_id.slice(0,8)}</p>
              <div><strong>{item.client_name}</strong> {item.client_phone &&
                <a className="phone" href={"tel:" + item.client_phone.replace(/[^+0-9]/g,"")}>{item.client_phone}</a>}</div>
              <p className="measurement-address">{item.address || "Адрес не указан"}</p>
              {active && (item.pending_address ? <div className="address-change">
                <p>Клиент просит изменить адрес</p>
                <strong>{item.pending_address}</strong>
                {remaining <= 0 ? <p role="alert">Время замера прошло. Согласовать адрес уже нельзя. Свяжитесь с клиентом.</p> :
                <div className="visit-actions">
                  <button className="btn btn-primary" disabled={busy} onClick={() => decide(item.id, "address", {accept: true, address: item.pending_address})}>Принять адрес</button>
                  <button className="btn btn-secondary" disabled={busy} onClick={() => decide(item.id, "address", {accept: false, address: item.pending_address})}>Отклонить</button>
                </div>}
              </div> : <>
                {item.pending_reschedule_at && <p>Ждём ответа клиента на перенос · {formatDateKey(item.pending_reschedule_at, zone)}, {formatTime(item.pending_reschedule_at, zone)}</p>}
                <div className="visit-actions">
                  {item.status === "scheduled" && remaining > 0 && !item.pending_reschedule_at &&
                    <button className="btn btn-primary" disabled={busy} onClick={() => decide(item.id, "confirm")}>Подтвердить</button>}
                  {item.status === "confirmed" && remaining <= 0 && !item.pending_reschedule_at &&
                    <button className="btn btn-secondary" disabled={busy} onClick={() => { if (window.confirm("Завершить замер №" + item.id + " и уведомить клиента?")) decide(item.id, "complete"); }}>Замер выполнен</button>}
                  <details>
                    <summary>Предложить перенос</summary>
                    <form onSubmit={event => {
                      event.preventDefault();
                      const [date, time] = String(new FormData(event.currentTarget).get("slot")).split("T");
                      decide(item.id, "proposal", {date, time});
                    }}>
                      <input className="form-input" aria-label="Новые дата и время" name="slot" required type="datetime-local" step="900" />
                      <button disabled={busy} className="btn btn-primary">Предложить клиенту</button>
                    </form>
                  </details>
                </div>
              </>)}
              {active && <div className="visit-actions">
                  <details>
                    <summary>Отменить замер</summary>
                    <form onSubmit={event => {
                      event.preventDefault();
                      const reason = String(new FormData(event.currentTarget).get("reason")).trim();
                      if (reason && window.confirm("Отменить замер №" + item.id + " и отправить причину клиенту?")) {
                        decide(item.id, "cancel", { reason });
                      }
                    }}>
                      <input className="form-input" aria-label="Причина отмены" name="reason" required maxLength={250} placeholder="Причина для клиента"/>
                      <button disabled={busy} className="btn btn-danger">Отменить и сообщить</button>
                    </form>
                  </details>
              </div>}
            </article>
          );})}
        </section>
      ))}
    </div>
  );
}
