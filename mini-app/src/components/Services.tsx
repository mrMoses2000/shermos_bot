import { useState } from "react";
import { apiPatch, apiPost, type ApiAuth } from "../api/client";
import { metadataOf, usePriceCells, type Price } from "./PriceCell";
import { isMatting, PriceRows, Section } from "./PriceTable";

const UNITS = { order: "за заказ", piece: "за штуку", sqm: "за м²" };
const MODES = { ask: "По просьбе клиента", always: "В каждом расчёте" };

/** Hardware and services. All of them are a part of the sum that the client gets. */
export default function Services({ initData, prices, onPriceSaved, onAdded }: {
  initData: ApiAuth;
  prices: Price[];
  onPriceSaved: (price: Price) => void;
  onAdded: (price: Price) => void;
}) {
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const { cell, problem } = usePriceCells(initData, onPriceSaved);
  const builtIn = prices.filter((p) => p.category === "addon" && !isMatting(p));
  const own = prices.filter((p) => p.category === "service");

  async function run(work: () => Promise<string>) {
    setBusy(true);
    setMessage("");
    try { setMessage(await work()); }
    catch { setMessage("Не удалось сохранить услугу. Повторите попытку."); }
    finally { setBusy(false); }
  }
  const patch = (price: Price, fields: Record<string, unknown>) => void run(async () => {
    onPriceSaved(await apiPatch<Price>(`/api/pricing/services/${price.id}`, initData, fields));
    return "Изменение сохранено.";
  });

  return (
    <Section title="Услуги и фурнитура" hint="Всё отсюда входит в сумму клиента: сразу или когда клиент попросит об услуге.">
      {problem && <div className="error-banner" role="alert">{problem}</div>}
      {builtIn.length > 0 && (
        <PriceRows head={["Название", "Цена"]} rows={builtIn.map((p) => ({ key: p.id, label: p.name, cell: cell(p) }))} />
      )}
      {own.map((p) => {
        const meta = metadataOf(p);
        const off = p.is_active === false;
        return (
          <article className={off ? "table-card service-row is-off" : "table-card service-row"} key={p.id}>
            <strong>{p.name}</strong>
            <span className="mono">{cell(p)}</span>
            <select className="form-select" aria-label={`Единица · ${p.name}`} value={String(meta.unit)} disabled={busy}
              onChange={(e) => patch(p, { unit: e.target.value })}>
              {Object.entries(UNITS).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
            </select>
            <select className="form-select" aria-label={`Когда считать · ${p.name}`} value={String(meta.mode)} disabled={busy}
              onChange={(e) => patch(p, { mode: e.target.value })}>
              {Object.entries(MODES).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
            </select>
            <button className="btn btn-secondary btn-sm" type="button" disabled={busy} onClick={() => patch(p, { is_active: off })}>
              {off ? "Включить" : "Выключить"}
            </button>
          </article>
        );
      })}
      <details className="table-card pricing-add-card">
        <summary>Добавить услугу</summary>
        <form className="form-grid" onSubmit={(e) => {
          e.preventDefault();
          const form = e.currentTarget;
          const fields = new FormData(form);
          void run(async () => {
            onAdded(await apiPost<Price>("/api/pricing/prices", initData, {
              name: fields.get("name"), amount: Number(fields.get("amount")), unit: fields.get("unit"), mode: fields.get("mode"),
            }));
            form.reset();
            return "Услуга добавлена. Бот уже считает с ней.";
          });
        }}>
          <input className="form-input" name="name" placeholder="Название, например монтаж" maxLength={100} required />
          <input className="form-input" type="number" name="amount" min="0" step="0.01" placeholder="Цена в USD" required />
          <select className="form-select" name="unit" aria-label="Единица">
            {Object.entries(UNITS).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          </select>
          <select className="form-select" name="mode" aria-label="Когда считать">
            {Object.entries(MODES).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          </select>
          <button className="btn btn-primary" disabled={busy}>Добавить</button>
        </form>
      </details>
      {message && <p role="status" className="section-subtitle">{message}</p>}
    </Section>
  );
}
