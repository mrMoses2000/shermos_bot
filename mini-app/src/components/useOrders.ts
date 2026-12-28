import { useCallback, useEffect, useRef, useState } from "react";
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

  const asked = useRef(0);

  /** `quiet` is the reload that nobody asked for: it only refreshes the orders that are already on the screen. */
  const load = useCallback((quiet = false) => {
    const mine = ++asked.current;
    return apiGet<{ items?: unknown }>("/api/orders?limit=" + limit, initData, quiet ? AbortSignal.timeout(DRAWING_MS) : undefined)
      .then((data) => {
        // A slow old answer must not bring back the stage from before a decision.
        if (mine !== asked.current) return;
        const items = Array.isArray(data.items) ? data.items as Order[] : [];
        setOrders((old) => {
          // Every answer has new links to the same files. The old link stays, so an open picture is not loaded again.
          const fresh = items.map((order) => {
            const before = old?.find((one) => one.request_id === order.request_id);
            return before?.preview && order.preview && JSON.stringify(before.render_paths) === JSON.stringify(order.render_paths)
              ? { ...order, preview: before.preview } : order;
          });
          return quiet && old ? old.map((order) => fresh.find((one) => one.request_id === order.request_id) ?? order) : fresh;
        });
        setFailed(false);
      })
      .catch(() => {
        if (quiet || mine !== asked.current) return;
        setFailed(true);
        setOrders((old) => old ?? []);
      });
  }, [initData, limit]);

  useEffect(() => { void load(); }, [load]);

  // A picture takes several minutes. It comes into an open list by itself. The next question waits for the answer to the last one.
  const drawing = orders?.some((order) => order.drawing) ?? false;
  useEffect(() => {
    if (!drawing || busy) return;
    let timer = 0;
    let over = false;
    const next = () => {
      timer = window.setTimeout(async () => {
        if (!document.hidden) await load(true);
        if (!over) next();
      }, DRAWING_MS);
    };
    next();
    return () => { over = true; clearTimeout(timer); };
  }, [drawing, busy, load]);

  const setStatus = useCallback(async (order: Order, status: string) => {
    if (busy) return;
    asked.current += 1;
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
