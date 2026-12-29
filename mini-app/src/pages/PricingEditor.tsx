import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, apiGet, apiPost, reason, type ApiAuth } from "../api/client";
import MaterialCards from "../components/MaterialCards";
import PolicyField from "../components/Policy";
import type { Kinds, Material, PartitionType, Price } from "../components/PriceCell";
import PricePreview from "../components/PricePreview";
import PriceTable from "../components/PriceTable";
import Services from "../components/Services";
import Spinner from "../components/Spinner";

export type PriceHistoryItem = {
  id: number;
  /** Either one sum has changed or the steps of a type, and those come in words. */
  price_id?: string | null;
  type_id?: string | null;
  name: string;
  old_amount: number | null;
  new_amount: number | null;
  old_steps?: string | null;
  new_steps?: string | null;
  currency: string;
  actor: string | null;
  created_at: string;
  can_restore: boolean;
};

function formatAmount(amount: number | null, currency: string): string {
  if (amount === null) return "—";
  const value = amount.toLocaleString("ru-RU", { maximumFractionDigits: 4 });
  return currency === "%" ? `${value}%` : `${value} ${currency}`;
}

const valueOf = (item: PriceHistoryItem, when: "old" | "new") =>
  item.type_id ? item[`${when}_steps`] ?? "—" : formatAmount(item[`${when}_amount`], item.currency);

const canRestore = (item: PriceHistoryItem) => Boolean(item.can_restore) && (item.type_id ? item.old_steps : item.old_amount) != null;

function formatBishkekTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("ru-RU", {
    timeZone: "Asia/Bishkek",
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

function maskActor(actor: string | null): string {
  if (!actor || !actor.trim()) return "Не указан";
  const trimmed = actor.trim();
  if (/[*•…]/.test(trimmed)) return trimmed;
  if (trimmed.includes("@")) {
    const [local, domain] = trimmed.split("@");
    return `${local.slice(0, 1)}•••@${domain}`;
  }
  const digits = trimmed.replace(/\D/g, "");
  if (digits.length >= 7) {
    return `•••${digits.slice(-4)}`;
  }
  return trimmed;
}

function put<T extends { id: string }>(list: T[], saved: T): T[] {
  return list.some((one) => one.id === saved.id) ? list.map((one) => (one.id === saved.id ? { ...one, ...saved } : one)) : [...list, saved];
}

export default function PricingEditor({ initData }: { initData: ApiAuth }) {
  const [prices, setPrices] = useState<Price[] | null>(null);
  const [types, setTypes] = useState<PartitionType[] | null>(null);
  const [materials, setMaterials] = useState<Material[] | null>(null);
  const [kinds, setKinds] = useState<Kinds | null>(null);
  const [failed, setFailed] = useState(false);
  const [rate, setRate] = useState<number | null>();
  const [history, setHistory] = useState<PriceHistoryItem[] | null>(null);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyError, setHistoryError] = useState("");
  const [historyMessage, setHistoryMessage] = useState("");
  const [restoringId, setRestoringId] = useState<number | null>(null);
  const historyOpenRef = useRef(false);
  const historyReqRef = useRef(0);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const loadPrices = useCallback(async () => {
    const [pricesData, typesData] = await Promise.all([
      apiGet<{ items: Price[] }>("/api/pricing/prices", initData),
      apiGet<{ items: PartitionType[] }>("/api/pricing/types", initData),
    ]);
    if (!mountedRef.current) return;
    setPrices(pricesData.items);
    setTypes(typesData.items);
  }, [initData]);

  const loadHistory = useCallback(async (clearError = true) => {
    const reqId = ++historyReqRef.current;
    setHistoryLoading(true);
    if (clearError) setHistoryError("");
    try {
      const data = await apiGet<{ items: PriceHistoryItem[] }>("/api/pricing/history", initData);
      if (mountedRef.current && reqId === historyReqRef.current) {
        setHistory(data.items);
      }
    } catch {
      if (mountedRef.current && reqId === historyReqRef.current) {
        setHistoryError("Не удалось загрузить историю изменений.");
      }
    } finally {
      if (mountedRef.current && reqId === historyReqRef.current) {
        setHistoryLoading(false);
      }
    }
  }, [initData]);

  const load = useCallback(async () => {
    const [, materialsData, kindsData] = await Promise.all([
      loadPrices(),
      apiGet<{ items: Material[] }>("/api/pricing/materials?include_inactive=true", initData),
      apiGet<Kinds>("/api/pricing/kinds", initData),
    ]);
    if (!mountedRef.current) return;
    setMaterials(materialsData.items);
    setKinds(kindsData);
    if (historyOpenRef.current) void loadHistory();
  }, [initData, loadPrices, loadHistory]);

  const start = useCallback(() => {
    setFailed(false);
    load().catch(() => {
      if (mountedRef.current) setFailed(true);
    });
  }, [load]);
  useEffect(start, [start]);

  const keep = (saved: Price) => setPrices((current) => put(current ?? [], saved));
  const keepType = (saved: PartitionType) => setTypes((current) => put(current ?? [], saved));

  const priceSaved = (saved: Price) => {
    keep(saved);
    if (historyOpenRef.current) void loadHistory();
  };
  const typeSaved = (saved: PartitionType) => {
    keepType(saved);
    if (historyOpenRef.current) void loadHistory();
  };

  const handleRestore = async (item: PriceHistoryItem) => {
    if (!canRestore(item) || restoringId !== null) return;
    const confirmed = window.confirm(
      `Вернуть прежнюю цену «${item.name}»: ${valueOf(item, "old")}?`,
    );
    if (!confirmed) return;

    setRestoringId(item.id);
    setHistoryError("");
    setHistoryMessage("");
    try {
      const restored = await apiPost<Price | PartitionType>(`/api/pricing/history/${item.id}/restore`, initData, {});
      if (!mountedRef.current) return;
      if ("steps" in restored) keepType(restored);  // Also for a surcharge that counts for one type only.
      else keep(restored);
      setHistoryMessage(`Цена «${item.name}» восстановлена.`);
      await loadHistory();
    } catch (err) {
      if (!mountedRef.current) return;
      setHistoryError(reason(err, "Не удалось восстановить цену. Повторите попытку."));
      if (err instanceof ApiError && err.status === 409) {
        await Promise.allSettled([loadPrices(), loadHistory(false)]);
      }
    } finally {
      if (mountedRef.current) setRestoringId(null);
    }
  };

  if (failed) {
    return (
      <div className="empty-state">
        <p role="alert">Не удалось загрузить материалы и цены. Проверьте интернет.</p>
        <button className="btn btn-primary" type="button" onClick={start}>Повторить</button>
      </div>
    );
  }
  if (!prices || !types || !materials || !kinds) return <Spinner />;
  const list = { initData, prices, onPriceSaved: priceSaved };
  return (
    <div className="page-stack">
      <div className="section-heading">
        <h2 className="section-title">Материалы и цены</h2>
        <p className="section-subtitle">Чтобы изменить доплату, нажмите на сумму, а у изделия нажмите «Изменить». Всё, что вы сохраните здесь, сразу идёт в расчёт и в ответы бота.</p>
      </div>
      <PolicyField initData={initData} field="usd_kgs" onSaved={setRate} />
      {(["glass", "frame"] as const).map((kind) => (
        <MaterialCards key={kind} kind={kind} materials={materials} {...list} reload={load} />
      ))}
      <PriceTable kinds={kinds} types={types} onTypeSaved={typeSaved} {...list} reload={loadPrices} />
      <Services {...list} reload={loadPrices} />
      <PricePreview initData={initData} kinds={kinds} materials={materials} prices={prices} types={types} rate={rate} />
      <details
        className="table-card price-history"
        onToggle={(e) => {
          const isOpen = e.currentTarget.open;
          const wasOpen = historyOpenRef.current;
          historyOpenRef.current = isOpen;
          if (isOpen && !wasOpen) {
            setHistoryMessage("");
            void loadHistory();
          }
        }}
      >
        <summary>История изменений цен</summary>
        <div className="price-history-toolbar">
          <p className="section-subtitle">Время указано по Бишкеку (UTC+6).</p>
          <button
            className="btn btn-secondary btn-sm"
            type="button"
            disabled={historyLoading || restoringId !== null}
            onClick={() => {
              setHistoryMessage("");
              void loadHistory();
            }}
          >
            {historyLoading ? "Обновление…" : "Обновить"}
          </button>
        </div>
        {historyMessage && <p role="status" className="price-history-status">{historyMessage}</p>}
        {historyError && <p role="alert" className="error-banner price-history-error">{historyError}</p>}
        {historyLoading && !history && (
          <p className="section-subtitle">Загрузка истории…</p>
        )}
        {!historyLoading && history && history.length === 0 && (
          <p className="section-subtitle">История изменений пока пуста.</p>
        )}
        {history && history.length > 0 && (
          <ul className="price-history-list">
            {history.map((item) => {
              return (
                <li className="price-history-item" key={item.id}>
                  <div className="price-history-top">
                    <span className="price-history-name">{item.name}</span>
                    <time className="price-history-time" dateTime={item.created_at}>
                      {formatBishkekTime(item.created_at)}
                    </time>
                  </div>
                  <div className="price-history-change mono">
                    <span className="text-muted">{valueOf(item, "old")}</span>
                    <span aria-hidden="true"> → </span>
                    <span className="price-history-new">{valueOf(item, "new")}</span>
                  </div>
                  <div className="price-history-footer">
                    <span className="price-history-actor">Изменил: {maskActor(item.actor)}</span>
                    {canRestore(item) && (
                      <button
                        className="btn btn-secondary btn-sm price-history-restore"
                        type="button"
                        disabled={restoringId !== null}
                        onClick={() => void handleRestore(item)}
                      >
                        {restoringId === item.id ? "Восстановление…" : "Восстановить"}
                      </button>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </details>
    </div>
  );
}
