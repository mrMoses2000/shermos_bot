import { useEffect, useState } from "react";
import { apiGet, type ApiAuth } from "../api/client";
import { Icon } from "../components/Layout";
import Spinner from "../components/Spinner";

type Stats = {
  total_orders: number;
  total_revenue: number;
  orders_today: number;
  pending_measurements: number;
};

const shortcuts = [
  ["pricing", "Цены и курс", "Ставки в USD и курс сома"],
  ["materials", "Материалы", "Цвет и наличие"],
  ["gallery", "Галерея работ", "Фотографии для клиентов"],
] as const;

export default function Dashboard({ initData }: { initData: ApiAuth }) {
  const [stats, setStats] = useState<Stats | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let ignore = false;
    apiGet<Stats>("/api/analytics/dashboard", initData)
      .then(data => { if (!ignore) setStats(data); })
      .catch(() => { if (!ignore) setFailed(true); });
    return () => { ignore = true; };
  }, [initData]);

  if (!stats && !failed) return <Spinner />;
  return (
    <div className="page-stack">
      <section className="overview">
        <p>{new Date().toLocaleDateString("ru-RU", {weekday:"long", day:"numeric", month:"long", timeZone:"Asia/Bishkek"})}</p>
        <h1>Обзор работы</h1>
        <a href="#measurements" className="btn btn-primary"><Icon id="measurements"/>Календарь замеров</a>
      </section>
      {failed && <p role="alert" className="error-banner">Не удалось загрузить показатели. Обновите страницу.</p>}
      {stats && <section className="metrics-grid">
        <a href="#measurements" className="metric-card">
          <span className="metric-label">Активные замеры</span>
          <strong className="metric-value">{stats.pending_measurements}</strong>
          <span className="metric-note">Новые и подтверждённые</span>
        </a>
        <a href="#orders" className="metric-card">
          <span className="metric-label">Заказы за 30 дней</span>
          <strong className="metric-value">{stats.total_orders}</strong>
          <span className="metric-note">Сегодня · {stats.orders_today}</span>
        </a>
        <a href="#orders" className="metric-card">
          <span className="metric-label">Сумма расчётов</span>
          <strong className="metric-value">{stats.total_revenue.toLocaleString("ru-RU")} USD</strong>
          <span className="metric-note">Все заказы за 30 дней</span>
        </a>
      </section>}
      <h2 className="card-title">Каталог</h2>
      <div className="quick-list">
        {shortcuts.map(([id, label, hint]) => <a href={"#" + id} key={id}>
          <Icon id={id}/><div>{label}<small>{hint}</small></div><span aria-hidden="true">→</span>
        </a>)}
      </div>
    </div>
  );
}
