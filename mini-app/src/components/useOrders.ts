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

const DRAWING_MS = 20000;

export function useOrders(initData: ApiAuth, limit = 200) {
  const [orders, setOrders] = useState<Order[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [changed, setChanged] = useState(0);

  const load = useCallback(() =>
    apiGet<{ items?: unknown }>("/api/orders?limit=" + limit, initData)
      .then((data) => {
        const items = Array.isArray(data.items) ? data.items as Order[] : [];
        // Every answer has new links to the same files. The old link stays, so an open picture is not loaded again.
        setOrders((old) => items.map((order) => {
          const before = old?.find((one) => one.request_id === order.request_id);
          return before?.preview && order.preview && JSON.stringify(before.render_paths) === JSON.stringify(order.render_paths)
            ? { ...order, preview: before.preview } : order;
        }));
        setFailed(false);
      })
      .catch(() => { setFailed(true); setOrders((old) => old ?? []); }), [initData, limit]);

  useEffect(() => { void load(); }, [load]);

  // A picture takes several minutes. It comes into an open list by itself.
  const drawing = orders?.some((order) => order.drawing) ?? false;
  useEffect(() => {
    if (!drawing) return;
    const timer = setInterval(() => { if (!document.hidden) void load(); }, DRAWING_MS);
    return () => clearInterval(timer);
  }, [drawing, load]);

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
