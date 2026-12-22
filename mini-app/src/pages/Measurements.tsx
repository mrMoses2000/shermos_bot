import { useEffect, useState } from "react";
import { ApiError, apiGet, apiPost, apiPatch, type ApiAuth } from "../api/client";
import MeasurementAlerts from "../components/MeasurementAlerts";
import MeasurementCalendar, { type Measurement } from "../components/MeasurementCalendar";
import Spinner from "../components/Spinner";

type Followup = {chat_id: number; name: string; last_at: string; last_id: number};
const filters = ["Активные", "Архив", "Связаться"] as const;

export default function Measurements({ initData }: { initData: ApiAuth }) {
  const [items, setItems] = useState<Measurement[] | null>(null);
  const [tasks, setTasks] = useState<Followup[] | null>(null);
  const [filter, setFilter] = useState<typeof filters[number]>("Активные");
  const [zone, setZone] = useState("Asia/Bishkek");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [refresh, setRefresh] = useState(0);
  async function decide(id: number, action: string, body: Record<string, unknown> = {}) {
    if (busy) return;
    setBusy(true);
    setMessage("");
    try {
      const base = "/api/measurements/";
      if (action === "dismiss") {
        await apiPost(base + "followups/" + id + "/dismiss", initData, {});
        setMessage("Задача закрыта.");
      } else {
        if (action === "cancel") {
          await apiPatch(base + id + "/status", initData, {status: "cancelled", ...body});
        } else {
          await apiPost(base + id + "/" + action, initData, body);
        }
        setMessage("Замер №" + id + " обновлён. Уведомление в очереди.");
      }
    } catch (err) {
      setMessage(err instanceof ApiError && [400,409].includes(err.status) && /[а-яё]/i.test(err.detail)
        ? err.detail : "Не удалось обновить запись. Проверьте её статус и повторите.");
    } finally {
      setBusy(false);
      setRefresh(n => n + 1);
    }
  }

  useEffect(() => {
    let ignore = false;
    apiGet<{ items: Measurement[]; timezone: string }>("/api/measurements?upcoming_only=false&limit=200", initData)
      .then(data => { if (!ignore) { setZone(data.timezone); setItems(data.items); } })
      .catch(() => { if (!ignore) { setMessage("Не удалось загрузить календарь."); setItems([]); } });
    apiGet<{ items: Followup[] }>("/api/measurements/followups", initData)
      .then(data => { if (!ignore) setTasks(data.items); })
      .catch(() => { if (!ignore) setTasks(null); });
    const timer = window.setTimeout(() => setRefresh(n => n + 1), 30000);
    return () => { ignore = true; window.clearTimeout(timer); };
  }, [initData, refresh]);

  if (!items) return <Spinner />;
  const active = items.filter(m => ["scheduled","confirmed"].includes(m.status)).reverse();
  const history = items.filter(m => !["scheduled","confirmed"].includes(m.status));
  const visible = filter === "Архив" ? history : active;
  return (
    <div className="page-stack">
      <div className="section-heading">
        <h2 className="section-title">Замеры</h2>
        <p className="section-subtitle">Время Бишкека · обновление каждые 30 секунд</p>
      </div>
      <MeasurementAlerts initData={initData} refresh={refresh} zone={zone} />
      <div className="visit-filters">
        {filters.map((label, i) => <button type="button" key={label} aria-pressed={filter === label}
          onClick={() => setFilter(label)}>{label} {[active.length,history.length,tasks?.length][i]}</button>)}
      </div>
      {message && <p role="status" className="visit-result">{message}
        <button type="button" aria-label="Закрыть" onClick={() => setMessage("")}>×</button></p>}
      {filter === "Связаться" ? <>
        <p className="section-subtitle">Проверьте переписку в WhatsApp. Когда свяжетесь с клиентом, закройте задачу.</p>
        {!tasks && <p role="alert">Список задач недоступен.</p>}
        {tasks?.length === 0 && <p>Нет клиентов, которым нужно напомнить о заказе.</p>}
        {tasks?.map(task => <article className="measurement-card" key={task.last_id}>
          <strong>{task.name || "Клиент"} · +{task.chat_id}</strong>
          <p className="section-subtitle">Последнее сообщение · {new Date(task.last_at).toLocaleString("ru-RU", { timeZone: zone })}</p>
          <div className="visit-actions">
            <a href={"https://wa.me/" + task.chat_id} className="btn btn-primary" target="_blank" rel="noreferrer">Открыть WhatsApp</a>
            <button className="btn btn-secondary" disabled={busy} onClick={() => void decide(task.last_id, "dismiss")}>Закрыть задачу</button>
          </div>
        </article>)}
      </> : visible.length === 0 ? <div className="empty-state">
        <p className="empty-state-text">{filter === "Архив" ? "Архив пуст." : "Активных замеров пока нет."}</p>
      </div> : <MeasurementCalendar items={visible} zone={zone} busy={busy} decide={decide} />}
    </div>
  );
}
