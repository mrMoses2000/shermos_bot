import { useEffect, useState } from "react";
import { apiGet, type ApiAuth } from "../api/client";
import MeasurementAlerts from "../components/MeasurementAlerts";
import { isActive, VisitCard, type Measurement } from "../components/MeasurementCalendar";
import Notice from "../components/Notice";
import { useChat } from "../components/ChatHost";
import OrderList, { isOpen } from "../components/OrderList";
import Spinner from "../components/Spinner";
import Undecided, { useUndecided } from "../components/Undecided";
import { useOrders } from "../components/useOrders";
import { useVisits } from "../components/useVisits";
import { amount, clock, dayInText, dayLabel, plural } from "../format";

type Stats = { total_orders: number; total_revenue: number; orders_today: number; pending_measurements: number };

/** A visit waits for a decision when nobody confirmed it, the address changed, or its time is over. */
function needsDecision(visit: Measurement) {
  if (!isActive(visit)) return false;
  if (visit.pending_address) return true;
  if (visit.pending_reschedule_at) return false;
  return visit.status === "scheduled" || Date.parse(visit.scheduled_time) <= Date.now();
}

export default function Dashboard({ initData }: { initData: ApiAuth }) {
  const visits = useVisits(initData);
  const orders = useOrders(initData, 50);
  const undecided = useUndecided(initData, visits.changed + orders.changed);
  const openChat = useChat();
  const [stats, setStats] = useState<Stats | null>(null);
  const [statsFailed, setStatsFailed] = useState(false);

  useEffect(() => {
    apiGet<Stats>("/api/analytics/dashboard", initData).then(setStats).catch(() => setStatsFailed(true));
  }, [initData]);

  if (!visits.items || !orders.orders) return <Spinner />;
  const { zone, busy, decide } = visits;
  const byTime = [...visits.items].filter(isActive).sort((a, b) => Date.parse(a.scheduled_time) - Date.parse(b.scheduled_time));
  const waiting = byTime.filter(needsDecision);
  const upcoming = byTime.filter((visit) => Date.parse(visit.scheduled_time) > Date.now());
  const next = upcoming[0];
  const calm = upcoming.filter((visit) => !needsDecision(visit)).slice(0, 4);
  const count = waiting.length;
  const waits = undecided.people.filter((person) => person.need === "answer").length;
  const silent = undecided.people.filter((person) => person.need === "word").length;
  const contacts = undecided.people.slice(0, Math.min(Math.max(waits + silent, 5), 10));
  const todo = [
    waits && `${waits} ${plural(waits, "клиент ждёт", "клиента ждут", "клиентов ждут")} ответа`,
    silent && `${silent} ${plural(silent, "клиенту", "клиентам", "клиентам")} пора написать`,
  ].filter(Boolean).join(", ");
  const latest = orders.orders.filter(isOpen).slice(0, 3);
  const heading = visits.failed ? "Обзор"
    : count ? `${count} ${plural(count, "дело ждёт", "дела ждут", "дел ждут")} вашего решения`
      : waits ? `${waits} ${plural(waits, "клиент ждёт", "клиента ждут", "клиентов ждут")} ответа`
        : undecided.loaded && !undecided.failed ? "Срочных дел нет" : "Обзор"; // Nothing is claimed that is not known.

  return (
    <div className="page-stack is-wide">
      <div className="section-heading has-action">
        <div>
          <h1 className="section-title">{heading}</h1>
          <p className="section-subtitle">
            {next ? `Ближайший замер ${dayInText(next.scheduled_time, zone)}, ${clock(next.scheduled_time, zone)}.` : visits.failed ? "" : "Назначенных замеров нет."}
            {todo && ` Без замера: ${todo}. Список внизу.`}
          </p>
        </div>
        <a href="#gallery/add" className="btn btn-secondary">Загрузить фото работы</a>
      </div>

      {visits.failed && <p role="alert" className="error-banner">Не удалось загрузить замеры. Проверьте интернет, список обновится сам.</p>}
      <MeasurementAlerts initData={initData} refresh={visits.refresh} zone={zone} />
      <Notice text={visits.message} onClose={() => visits.setMessage("")} />

      {waiting.length > 0 && (
        <section className="block">
          <h2>Замеры ждут решения</h2>
          <div className="sheet">
            {waiting.map((visit) => (
              <VisitCard key={visit.id} visit={visit} zone={zone} busy={busy} decide={decide} initData={initData}
                next={visit.id === next?.id} withDay />
            ))}
          </div>
        </section>
      )}

      <section className="block">
        <div className="block-head"><h2>Ближайшие замеры</h2><a href="#measurements">Все замеры</a></div>
        {calm.length ? (
          <ol className="agenda">
            {calm.map((visit) => (
              <li key={visit.id} className={visit.id === next?.id ? "is-next" : undefined}>
                <strong>{clock(visit.scheduled_time, zone)}</strong>
                <span>{dayLabel(visit.scheduled_time, zone)}</span>
                <span>{visit.address || "Адрес не указан"}{visit.client_name && ` · ${visit.client_name}`}</span>
                <div className="links"><button type="button" onClick={() => openChat(`/api/measurements/${visit.id}/chat`)}>Переписка</button></div>
              </li>
            ))}
          </ol>
        ) : !visits.failed && <p className="note">Подтверждённых замеров впереди нет.</p>}
      </section>

      <section className="block">
        <div className="block-head"><h2>Текущие заказы</h2><a href="#orders">Все заказы</a></div>
        <Notice text={orders.message} onClose={() => orders.setMessage("")} />
        {orders.failed && <p role="alert" className="error-banner">Не удалось загрузить заказы.</p>}
        {latest.length ? <OrderList orders={latest} busy={orders.busy} zone={zone} onStatus={orders.setStatus} />
          : !orders.failed && <p className="note">Текущих заказов нет. Новый расчёт из WhatsApp появится здесь.</p>}
      </section>

      {(undecided.failed || undecided.people.length > 0 || undecided.message) && (
        <section className="block">
          <div className="block-head"><h2>Пока без замера</h2><a href="#orders/undecided">Все контакты</a></div>
          {undecided.failed && <p role="alert" className="error-banner">Не удалось загрузить контакты без замера.</p>}
          <Notice text={undecided.message} onClose={() => undecided.setMessage("")} />
          {contacts.length > 0 && <Undecided people={contacts} zone={undecided.zone} busy={undecided.busy} onClose={undecided.close} />}
          {waits + silent > contacts.length && <p className="note">Показаны первые {contacts.length}, остальные по ссылке «Все контакты».</p>}
        </section>
      )}

      <section className="block">
        <div className="block-head"><h2>За 30 дней</h2><a href="#gallery">Галерея работ</a></div>
        {statsFailed && <p role="alert" className="error-banner">Не удалось загрузить показатели. Остальные разделы работают.</p>}
        {stats && (
          <dl className="numbers">
            <div><dt>Расчётов</dt><dd>{stats.total_orders}</dd></div>
            <div><dt>На сумму</dt><dd>{amount(stats.total_revenue, "USD")}</dd></div>
            <div><dt>Из них сегодня</dt><dd>{stats.orders_today}</dd></div>
          </dl>
        )}
      </section>
    </div>
  );
}
