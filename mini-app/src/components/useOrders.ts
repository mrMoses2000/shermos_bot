import { useCallback, useEffect, useState } from "react";
import { ApiError, apiGet, apiPatch, type ApiAuth } from "../api/client";
import type { Order } from "./OrderList";

const DONE: Record<string, string> = {
  new: "Заказ возвращён в расчёт.",
  confirmed: "Этап заказа: согласован.",
  in_progress: "Этап заказа: в работе.",
  completed: "Этап заказа: готово.",
  cancelled: "Заказ отменён.",
};

export function useOrders(initData: ApiAuth, limit = 200) {
  const [orders, setOrders] = useState<Order[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [changed, setChanged] = useState(0);

  const load = useCallback(() =>
    apiGet<{ items?: unknown }>("/api/orders?limit=" + limit, initData)
      .then((data) => { setOrders(Array.isArray(data.items) ? data.items as Order[] : []); setFailed(false); })
      .catch(() => { setFailed(true); setOrders((old) => old ?? []); }), [initData, limit]);

  useEffect(() => { void load(); }, [load]);

  const setStatus = useCallback(async (order: Order, status: string) => {
    if (busy) return;
    setBusy(true);
    setMessage("");
    try {
      await apiPatch("/api/orders/" + encodeURIComponent(order.request_id) + "/status", initData, { status });
      setChanged((n) => n + 1);
      await load();
      setMessage(DONE[status] ?? "Этап заказа изменён.");
    } catch (err) {
      setMessage(err instanceof ApiError && /[а-яё]/i.test(err.detail) ? err.detail : "Этап не изменился. Повторите через минуту.");
    } finally {
      setBusy(false);
    }
  }, [busy, initData, load]);

  return { orders, failed, busy, message, setMessage, setStatus, changed };
}
