import { useEffect, useState } from "react";
import { apiGet, apiPost, type ApiAuth } from "../api/client";
import MeasurementCalendar, { type Measurement } from "../components/MeasurementCalendar";
import Spinner from "../components/Spinner";

export default function Measurements({ initData }: { initData: ApiAuth }) {
  const [items, setItems] = useState<Measurement[] | null>(null);

  const [zone, setZone] = useState("Asia/Bishkek");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [refresh, setRefresh] = useState(0);
  async function decide(id: number, action: string, value = "") {
    setBusy(true);
    const [date, time] = value.split("T");
    try {
      await apiPost("/api/measurements/" + id + "/" + action, initData, {date, time});
      setMessage("Замер №" + id + " обновлён. Уведомление в очереди.");
      setRefresh(n => n + 1);
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Проверьте время и повторите.");
    } finally { setBusy(false); }
  }

  useEffect(() => {
    apiGet<{ items: Measurement[]; timezone: string }>("/api/measurements?upcoming_only=false&limit=200", initData)
      .then(data => { setZone(data.timezone); setItems(data.items.filter(m => ["scheduled","confirmed"].includes(m.status)).reverse()); })
      .catch(() => {setMessage("Не удалось загрузить календарь."); setItems([]);});
    const timer = window.setTimeout(() => setRefresh(n => n + 1), 30000);
    return () => window.clearTimeout(timer);
  }, [initData, refresh]);

  if (!items) return <Spinner />;
  if (items.length === 0) {
    return (
      <div className="empty-state">
        <div className="empty-state-icon" aria-hidden="true">
          📅
        </div>
        <p className="empty-state-text">{message || "Активных замеров пока нет."}</p>
      </div>
    );
  }
  return (
    <div className="page-stack">
      <div className="section-heading">
        <h2 className="section-title">Замеры</h2>
        <p className="section-subtitle">Часовой пояс · {zone}</p>
      </div>
      <p role="status">{message}</p>
      <MeasurementCalendar items={items} zone={zone} busy={busy} decide={decide} />
    </div>
  );
}
