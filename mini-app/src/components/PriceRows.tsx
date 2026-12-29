import { useState, type ReactNode } from "react";
import { apiPost, reason } from "../api/client";
import PriceCell, { NOT_SAVED, type Price, type PriceList } from "./PriceCell";

export function Section({ title, hint, children }: { title: string; hint?: string; children: ReactNode }) {
  return (
    <section className="pricing-section">
      <h3 className="pricing-section-title">{title}</h3>
      {hint && <p className="pricing-section-hint">{hint}</p>}
      {children}
    </section>
  );
}

/** What is on sale and, quietly below it, what is not. */
export function PriceRows<T extends { is_active?: boolean }>({ prices, row }: { prices: T[]; row: (price: T) => ReactNode }) {
  const off = prices.filter((p) => p.is_active === false);
  const on = prices.filter((p) => p.is_active !== false);
  return (
    <>
      {on.length > 0 && <div className="table-card">{on.map(row)}</div>}
      {off.length > 0 && (
        <div className="table-card price-off">
          <p>Убрано, бот это не предлагает</p>
          {off.map(row)}
        </div>
      )}
    </>
  );
}

/** Only the fields that were edited here: the others could have been changed on another device. */
export function changed<T extends object>(before: T, now: T): Partial<T> {
  return Object.fromEntries(Object.entries(now).filter(([key, value]) => value !== before[key as keyof T])) as Partial<T>;
}

type RowOptions = { name?: string; about?: string; sample?: ReactNode; field?: "amount" | "threshold_sqm"; constant?: boolean; children?: ReactNode };

/** Rows of prices, one saving at a time. The answer stands where the owner pressed the button. */
export function usePriceRows({ initData, onPriceSaved, reload }: Omit<PriceList, "prices">) {
  const [busy, setBusy] = useState(false);
  const [answer, setAnswer] = useState({ at: "", text: "", bad: false });

  async function run(at: string, work: () => Promise<string>) {
    if (busy) return;
    setBusy(true);
    setAnswer({ at: "", text: "", bad: false });
    try { setAnswer({ at, text: await work(), bad: false }); }
    catch (error) {
      setAnswer({ at, text: reason(error, NOT_SAVED), bad: true });
      await reload().catch(() => undefined);
    } finally { setBusy(false); }
  }

  const answerAt = (at: string) => answer.at === at && (
    <p className={answer.bad ? "error-banner" : "info-banner"} role={answer.bad ? "alert" : "status"}>{answer.text}</p>
  );
  const cell = (price: Price, field?: RowOptions["field"]) => (
    <PriceCell initData={initData} price={price} field={field} onPriceSaved={onPriceSaved} reload={reload} />
  );
  const row = (price: Price, { name = price.name, about, sample, field, constant, children }: RowOptions = {}) => {
    const off = price.is_active === false;
    return (
      <article className={off ? "price-row is-off" : "price-row"} key={price.id + (field ?? "")}>
        {sample}
        <div className="price-name">
          <strong>{name}</strong>
          {about && <p>{about}</p>}
        </div>
        {cell(price, field)}
        {!constant && (
          <button className="price-switch" type="button" disabled={busy} aria-label={`${off ? "Вернуть" : "Убрать"}: ${name}`}
            onClick={() => void run(price.id, async () => {
              onPriceSaved(await apiPost<Price>(`/api/pricing/prices/${price.id}/active`, initData, { is_active: off }));
              return off ? "Бот снова это предлагает." : "Бот это больше не предлагает. Можно вернуть.";
            })}>
            {off ? "Вернуть" : "Убрать"}
          </button>
        )}
        {children}
        {!constant && answerAt(price.id)}
      </article>
    );
  };
  return { busy, run, answerAt, cell, row };
}
