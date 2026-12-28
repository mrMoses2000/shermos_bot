import { useCallback, useEffect, useState } from "react";
import { ApiError, apiGet, apiPatch, apiPost, type ApiAuth } from "../api/client";
import { isMaster } from "../auth";
import { ZONE } from "../format";
import type { Measurement } from "./MeasurementCalendar";

export type Followup = { chat_id: number; name: string; last_at: string; last_id: number };

const list = <T,>(value: unknown): T[] => (Array.isArray(value) ? (value as T[]) : []);

/** Visits, follow-ups and every decision about them. Used by the calendar and the overview. */
export function useVisits(initData: ApiAuth) {
  const [items, setItems] = useState<Measurement[] | null>(null);
  const [tasks, setTasks] = useState<Followup[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [zone, setZone] = useState(ZONE);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [changed, setChanged] = useState(0);

  useEffect(() => {
    let ignore = false;
    apiGet<{ items?: unknown; timezone?: string }>("/api/measurements?upcoming_only=false&limit=200", initData)
      .then((data) => {
        if (ignore) return;
        setZone(data.timezone || ZONE);
        setItems(list<Measurement>(data.items));
        setFailed(false);
      })
      .catch(() => { if (!ignore) { setFailed(true); setItems((old) => old ?? []); } });
    // The owner has these clients in the list of those without a visit, a master only here.
    if (isMaster()) apiGet<{ items?: unknown }>("/api/measurements/followups", initData)
      .then((data) => { if (!ignore) setTasks(list<Followup>(data.items)); })
      .catch(() => { /* The old list stays, the next request comes in half a minute. */ });
    const timer = window.setTimeout(() => setRefresh((n) => n + 1), 30000);
    return () => { ignore = true; window.clearTimeout(timer); };
  }, [initData, refresh]);

  const decide = useCallback(async (id: number, action: string, body: Record<string, unknown> = {}) => {
    if (busy) return;
    setBusy(true);
    setMessage("");
    const base = "/api/measurements/";
    try {
      if (action === "dismiss") {
        await apiPost(base + "followups/" + id + "/dismiss", initData, {});
        setMessage("Задача закрыта.");
      } else {
        if (action === "cancel") await apiPatch(base + id + "/status", initData, { status: "cancelled", ...body });
        else await apiPost(base + id + "/" + action, initData, body);
        setMessage("Замер №" + id + " обновлён. Уведомление в очереди.");
      }
    } catch (err) {
      setMessage(err instanceof ApiError && [400, 409].includes(err.status) && /[а-яё]/i.test(err.detail)
        ? err.detail : "Не удалось обновить запись. Проверьте её статус и повторите.");
    } finally {
      setBusy(false);
      setRefresh((n) => n + 1);
      setChanged((n) => n + 1);
    }
  }, [busy, initData]);

  return { items, tasks, failed, zone, busy, message, setMessage, refresh, changed, decide };
}
