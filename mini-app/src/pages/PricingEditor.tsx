import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, apiGet, apiPost, type ApiAuth } from "../api/client";
import PriceTable, { type Material, type Price } from "../components/PriceTable";
import PolicyField from "../components/Policy";
import Spinner from "../components/Spinner";

export type PriceHistoryItem = {
  id: number;
  price_id: string;
  name: string;
  old_amount: number | null;
  new_amount: number;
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

export default function PricingEditor({ initData }: { initData: ApiAuth }) {
  const [issue, setIssue] = useState("");
  const [prices, setPrices] = useState<Price[] | null>(null);
  const [materials, setMaterials] = useState<Material[] | null>(null);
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
    const pricesData = await apiGet<{ items: Price[] }>("/api/pricing/prices", initData);
    if (mountedRef.current) setPrices(pricesData.items);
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

  useEffect(() => {
    Promise.all([
      apiGet<{ items: Price[] }>("/api/pricing/prices", initData),
      apiGet<{ items: Material[] }>("/api/pricing/materials", initData)
    ])
      .then(([pricesData, materialsData]) => {
        if (!mountedRef.current) return;
        setPrices(pricesData.items);
        setMaterials(materialsData.items);
      })
      .catch(() => {
        if (!mountedRef.current) return;
        setPrices([]);
        setMaterials([]);
      });
  }, [initData]);

  const handleRestore = async (item: PriceHistoryItem) => {
    if (!item.can_restore || item.old_amount == null || restoringId !== null) return;
    const confirmed = window.confirm(
      `Вернуть цену «${item.name}» к значению ${formatAmount(item.old_amount, item.currency)}?`,
    );
    if (!confirmed) return;

    setRestoringId(item.id);
    setHistoryError("");
    setHistoryMessage("");
    try {
      const restored = await apiPost<Price>(`/api/pricing/history/${item.id}/restore`, initData, {});
      if (!mountedRef.current) return;
      setPrices((current) => {
        const list = current || [];
        const exists = list.some((price) => String(price.id) === String(restored.id));
        return exists
          ? list.map((price) => (String(price.id) === String(restored.id) ? restored : price))
          : [...list, restored];
      });
      setHistoryMessage(`Цена «${restored.name}» восстановлена.`);
      await loadHistory();
    } catch (err) {
      if (!mountedRef.current) return;
      if (err instanceof ApiError && err.status === 409) {
        setHistoryError(
          /[а-яё]/i.test(err.detail)
            ? err.detail
            : "Запись устарела — прайс и история обновлены.",
        );
        await Promise.allSettled([loadPrices(), loadHistory(false)]);
      } else {
        setHistoryError(
          err instanceof ApiError && err.status === 400 && /[а-яё]/i.test(err.detail)
            ? err.detail
            : "Не удалось восстановить цену. Повторите попытку.",
        );
      }
    } finally {
      if (mountedRef.current) setRestoringId(null);
    }
  };

  if (!prices || !materials) return <Spinner />;
  if (prices.length === 0) {
    return (
      <div className="empty-state">
        <div className="empty-state-icon" aria-hidden="true">
          <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
            <rect x="2" y="5" width="20" height="14" rx="2" />
            <path d="M2 10h20" />
          </svg>
        </div>
        <p className="empty-state-text">Прайс-лист пока не загружен.</p>
      </div>
    );
  }
  return (
    <div className="page-stack">
      <div className="section-heading">
        <h2 className="section-title">Цены</h2>
        <p className="section-subtitle">Нажмите на сумму. Введите новое значение и сохраните его.</p>
      </div>
      <PolicyField initData={initData} field="usd_kgs"/>
      <details className="table-card pricing-add-card">
        <summary>Добавить услугу в прайс</summary>
        <p className="section-subtitle">Дополнительные услуги согласуются отдельно. В автоматический расчёт они не входят.</p>
        <form className="form-grid" onSubmit={async e => {
          e.preventDefault();
          const form = e.currentTarget;
          const fields = new FormData(form);
          try {
            const item = await apiPost<Price>("/api/pricing/prices", initData, {
              name: fields.get("name"), amount: Number(fields.get("amount")), unit: fields.get("unit")
            });
            setPrices(prev => [...(prev || []), item]);
            setIssue("Услуга добавлена");
            form.reset();
            if (historyOpenRef.current) {
              void loadHistory();
            }
          } catch { setIssue("Не удалось добавить услугу"); }
        }}>
          <input className="form-input" name="name" placeholder="Название услуги" maxLength={100} required />
          <input className="form-input" type="number" name="amount" min="0" step="0.01" placeholder="Цена в USD" required />
          <select className="form-select" name="unit"><option value="piece">За штуку</option><option value="sqm">За м²</option></select>
          <button className="btn btn-primary">Добавить</button>
        </form>
        <p role="status">{issue}</p>
      </details>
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
              const canRestore = Boolean(item.can_restore) && item.old_amount != null;
              return (
                <li className="price-history-item" key={item.id}>
                  <div className="price-history-top">
                    <span className="price-history-name">{item.name}</span>
                    <time className="price-history-time" dateTime={item.created_at}>
                      {formatBishkekTime(item.created_at)}
                    </time>
                  </div>
                  <div className="price-history-change mono">
                    <span className="text-muted">{formatAmount(item.old_amount, item.currency)}</span>
                    <span aria-hidden="true"> → </span>
                    <span className="price-history-new">{formatAmount(item.new_amount, item.currency)}</span>
                  </div>
                  <div className="price-history-footer">
                    <span className="price-history-actor">Изменил: {maskActor(item.actor)}</span>
                    {canRestore && (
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
      <PriceTable
        initData={initData}
        materials={materials}
        prices={prices}
        onMaterialSaved={(saved) =>
          setMaterials((current) =>
            (current || []).map((material) => (material.id === saved.id ? saved : material))
          )
        }
        onPriceSaved={(saved) => {
          setPrices((current) =>
            (current || []).map((price) => (String(price.id) === String(saved.id) ? saved : price))
          );
          if (historyOpenRef.current) {
            void loadHistory();
          }
        }}
      />
    </div>
  );
}
