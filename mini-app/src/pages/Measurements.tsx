import { useState } from "react";
import type { ApiAuth } from "../api/client";
import { isMaster } from "../auth";
import Followups from "../components/Followups";
import MeasurementAlerts from "../components/MeasurementAlerts";
import MeasurementCalendar, { isActive } from "../components/MeasurementCalendar";
import Notice from "../components/Notice";
import Spinner from "../components/Spinner";
import { useVisits } from "../components/useVisits";

type Filter = "Активные" | "Связаться" | "Архив";
/** The owner has clients without a visit in «Заказы». A master sees them only here. */
const filters = (): Filter[] => (isMaster() ? ["Активные", "Связаться", "Архив"] : ["Активные", "Архив"]);

export default function Measurements({ initData }: { initData: ApiAuth }) {
  const { items, tasks, failed, zone, busy, message, setMessage, refresh, decide } = useVisits(initData);
  const [filter, setFilter] = useState<Filter>("Активные");

  if (!items) return <Spinner />;
  const active = items.filter(isActive).reverse();
  const history = items.filter((visit) => !isActive(visit));
  const unknown = failed && items.length === 0;
  const counts = {
    "Активные": unknown ? undefined : active.length,
    "Связаться": tasks?.length,
    "Архив": unknown ? undefined : history.length,
  };
  const visible = filter === "Архив" ? history : active;

  return (
    <div className="page-stack">
      <div className="section-heading">
        <h1 className="section-title">Замеры</h1>
        <p className="section-subtitle">Время по Бишкеку. Список обновляется сам каждые 30 секунд.</p>
      </div>
      {failed && <p role="alert" className="error-banner">Не удалось загрузить календарь. Проверьте интернет, список обновится сам.</p>}
      <MeasurementAlerts initData={initData} refresh={refresh} zone={zone} />
      <div className="visit-filters" role="group" aria-label="Какие замеры показать">
        {filters().map((label) => (
          <button type="button" key={label} aria-pressed={filter === label} onClick={() => setFilter(label)}>
            {label} <span>{counts[label] ?? "—"}</span>
          </button>
        ))}
      </div>
      <Notice text={message} onClose={() => setMessage("")} />
      {filter === "Связаться" ? (
        <>
          <p className="section-subtitle">Эти клиенты не ответили на расчёт. Напишите им, потом закройте задачу.</p>
          {!tasks && <p role="alert" className="error-banner">Список задач не загрузился. Он обновится сам.</p>}
          {tasks?.length === 0 && <div className="empty-state"><p>Все клиенты ответили. Напоминать никому не нужно.</p></div>}
          {Boolean(tasks?.length) && <Followups tasks={tasks!} zone={zone} busy={busy} decide={decide} />}
        </>
      ) : visible.length === 0 ? (
        !failed && <div className="empty-state">
          <p>{filter === "Архив" ? "Здесь появятся выполненные и отменённые замеры." : "Активных замеров нет. Новая запись из WhatsApp появится здесь сама."}</p>
        </div>
      ) : (
        <MeasurementCalendar items={visible} zone={zone} busy={busy} decide={decide} initData={initData} />
      )}
    </div>
  );
}
